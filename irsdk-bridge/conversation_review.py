#!/usr/bin/env python3
"""Link every Driver utterance in a debug log to the reply and list what needs a human look.

The output holds automatic candidates only. Whether a reply really missed the intent or contradicted
something is a human judgement: the `verdict` field is always left empty. Reads local files only.
"""
import argparse
import difflib
import json
import re

from analyze_debug_corpus import extract_failures

TIME_RE = re.compile(r'^\[(\d{2}):(\d{2}):(\d{2})\]')
CONVO_RE = re.compile(r'CONVO \[(?P<tag>[A-Za-z_]+)\]\s?(?P<body>.*)$')
FINAL_RE = re.compile(r'^uid=(?P<uid>\S+) outcome=(?P<outcome>\S+) kind=(?P<kind>\S+).*?tts_text="(?P<text>.*?)" overlay_text=')
REPLY_KINDS = ('reply', 'reply_chunk')
PLAYED = ('completed',)
NO_REPLY_AFTER_S = 20
REPLY_WINDOW_S = 90        # これより後の返答音声は、この発言への返答と結び付けない
TEXT_ONLY_WINDOW_S = 5     # 返答音声の記録が無い時だけ、直後の本文行を返答の候補にする
REPEAT_WINDOW_S = 180
CORRECTION_RE = re.compile(r"違う|ちがう|そうじゃな|理解してな|わかってな|分かってな|聞いてな|話になら|いい加減|that'?s wrong|not what i|you'?re not listening", re.I)
QUESTION_RE = re.compile(r"[?？]|かな|(?:る|た|い)の$|ですか|どう|何|なに|いつ|どこ|誰|なぜ|なんで|わかる|教えて|\b(?:what|when|how|why|who|where|can you)\b", re.I)
BARE_RE = re.compile(r"^(?:了解|わかった|はい|うん|OK|オーケー|copy|roger|got it)[。.!！、\s]*$", re.I)


def _seconds(line):
    match = TIME_RE.match(line)
    if not match:
        return None
    return int(match[1]) * 3600 + int(match[2]) * 60 + int(match[3])


def _elapsed(later, earlier):
    if later is None or earlier is None:
        return None
    return (later - earlier) % 86400


def _norm(text):
    return re.sub(r'[\s、。,.!！?？]+', '', str(text or '')).lower()


def read_turns(lines):
    """Driver発言ごとに、次の発言までに出た返答・再生結果・経路を束ねる。"""
    numbered = list(enumerate(lines, 1))
    turns, current, owner, seen = [], None, {}, set()
    for number, line in numbered:
        match = CONVO_RE.search(line)
        if not match:
            continue
        tag, body = match['tag'], match['body'].strip()
        # 同じ行が main/bridge の二重記録になるため、時刻＋本文が同じ行は1回だけ読む。
        key = (_seconds(line), tag, body)
        if key in seen:
            continue
        seen.add(key)
        if tag == 'USER':
            current = {'line': number, 'at': _seconds(line), 'time': line[1:9], 'driver': body,
                       'replies': [], 'spoken': [], 'routes': [], 'events': []}
            turns.append(current)
            continue
        if tag == 'UTTERANCE_FINAL':
            final = FINAL_RE.search(body)
            if not final or final['kind'] not in REPLY_KINDS:
                continue
            uid = (final['uid'], final['text'])
            if uid not in owner:
                if current is None or (_elapsed(_seconds(line), current['at']) or 0) > REPLY_WINDOW_S:
                    continue
                owner[uid] = {'uid': final['uid'], 'text': final['text'], 'outcome': final['outcome'],
                              'after_s': _elapsed(_seconds(line), current['at'])}
                current['spoken'].append(owner[uid])
            else:
                owner[uid]['outcome'] = final['outcome']
            continue
        if current is None:
            continue
        if tag == 'LunaJP' or tag.startswith('Luna'):
            current['replies'].append({'text': body, 'line': number, 'after_s': _elapsed(_seconds(line), current['at'])})
        elif tag in ('INTENT_ROUTE', 'LOCAL_INTENT_ROUTE'):
            current['routes'].append(body)
        elif tag in ('TELEMETRY_TRUTH_GATE', 'DISPUTE_DETECTED', 'STRATEGY_PROJECTION', 'SPEAK_PRECHECK'):
            current['events'].append({'tag': tag, 'detail': body[:200], 'line': number})
    return turns


def review(lines):
    lines = list(lines)
    turns = read_turns(lines)
    failures = extract_failures(enumerate(lines, 1))
    for index, turn in enumerate(turns):
        end = turns[index + 1]['line'] if index + 1 < len(turns) else len(lines) + 1
        turn['failures'] = [f for f in failures if turn['line'] < f['line'] < end]
        found = []

        def add(kind, why, **extra):
            found.append({'kind': kind, 'why': why, 'verdict': None, **extra})

        # 本文行には自動無線も混ざるので、返答は返答音声の記録を正にする。
        answers = turn['spoken'] or [r for r in turn['replies'] if r['after_s'] is not None and r['after_s'] <= TEXT_ONLY_WINDOW_S][:1]
        turn['answers'] = answers
        turn['answer_source'] = 'reply_audio' if turn['spoken'] else 'text_line_only' if answers else 'none'
        texts = [a['text'] for a in answers] + [f['reply'] for f in turn['failures'] if not answers and f.get('reply')]
        times = [a['after_s'] for a in answers if a['after_s'] is not None]
        if not texts:
            add('unanswered', '次のDriver発言までに返答の記録が無い')
        elif times and min(times) > NO_REPLY_AFTER_S:
            add('unanswered', '最初の返答まで%d秒（その間の自動無線かもしれない）' % min(times))
        if turn['failures']:
            causes = sorted({str(f.get('cause')) for f in turn['failures']})
            add('failure_reply', '行き詰まり・破棄の返答 %d件（原因 %s）' % (len(turn['failures']), ', '.join(causes)))
        if any(e['tag'] == 'TELEMETRY_TRUTH_GATE' for e in turn['events']):
            add('discarded_reply', '生成した返答の一部または全部を捨てた')
        cut = [s for s in turn['spoken'] if s['outcome'] not in PLAYED]
        if cut:
            add('interruption', '返答の再生完了が記録されていない: %s' % ', '.join(sorted({s['outcome'] for s in cut})))
        if QUESTION_RE.search(turn['driver']) and texts and all(BARE_RE.match(t) for t in texts):
            add('intent_mismatch', '問いに相づちだけを返している')
        if CORRECTION_RE.search(turn['driver']) or any(e['tag'] == 'DISPUTE_DETECTED' for e in turn['events']):
            previous = turns[index - 1] if index else None
            add('contradiction', 'Driverが直前の返答を訂正・不満（どちらが正しいかは人が照合）',
                previous_line=previous['line'] if previous else None)
        for earlier in turns[:index]:
            gap = _elapsed(turn['at'], earlier['at'])
            if gap is None or gap > REPEAT_WINDOW_S or len(_norm(turn['driver'])) < 5:
                continue
            if difflib.SequenceMatcher(None, _norm(turn['driver']), _norm(earlier['driver'])).ratio() >= 0.6:
                add('repeated_question', '%d秒前とほぼ同じ発言' % gap, earlier_line=earlier['line'])
                break
        for text in texts:
            if len(_norm(text)) < 8:
                continue
            same = [e for e in turns[:index] if _norm(text) in {_norm(a['text']) for a in e['answers']}
                    and _norm(e['driver']) != _norm(turn['driver'])]
            if same:
                add('repeated_reply', '別の発言と同じ返答文', earlier_line=same[-1]['line'])
                break
        turn['candidates'] = found
    counts = {}
    for turn in turns:
        for item in turn['candidates']:
            counts[item['kind']] = counts.get(item['kind'], 0) + 1
    return {'summary': {'driver_turns': len(turns), 'turns_with_candidates': sum(bool(t['candidates']) for t in turns),
                        'candidate_counts': counts, 'judgement': 'automatic_candidates_only'}, 'turns': turns}


def markdown(result, source):
    s = result['summary']
    out = ['# 会話点検（自動抽出の候補。判定は人が行う）', '', 'ログ: %s' % source,
           'Driver発言 %d件／候補あり %d件／内訳 %s' % (s['driver_turns'], s['turns_with_candidates'], json.dumps(s['candidate_counts'], ensure_ascii=False)),
           '原文は音声認識の結果。候補の無い発言も、正しく答えたと確認したわけではない。', '']
    for number, turn in enumerate(result['turns'], 1):
        out.append('## [%d] %s 行%d' % (number, turn['time'], turn['line']))
        out.append('- Driver: %s' % turn['driver'])
        for answer in turn['answers']:
            out.append('- 返答: %s（%s）' % (answer['text'], answer.get('outcome') or '再生の記録なし'))
        for item in turn['candidates']:
            out.append('- 候補 %s: %s' % (item['kind'], item['why']))
        out.append('- 人の判定: ')
        out.append('')
    return '\n'.join(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log')
    parser.add_argument('--markdown')
    parser.add_argument('--json')
    args = parser.parse_args()
    with open(args.log, 'r', encoding='utf-8', errors='replace') as handle:
        result = review(handle.read().splitlines())
    if args.markdown:
        with open(args.markdown, 'w', encoding='utf-8') as handle:
            handle.write(markdown(result, args.log.replace('\\', '/').split('/')[-1]) + '\n')
    if args.json:
        with open(args.json, 'w', encoding='utf-8') as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
    print(json.dumps(result['summary'], ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
