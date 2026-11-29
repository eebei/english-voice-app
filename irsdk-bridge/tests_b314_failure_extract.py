#!/usr/bin/env python3
"""B314 Owner 2026-11-29：行き詰まり・断りの返答をログから抜き出す（構造タグ／タグの無い古いログ）。"""
import json
import analyze_debug_corpus as corpus

passed = failed = 0


def check(name, ok, detail=None):
    global passed, failed
    print(('✅ ' if ok else '❌ ') + name + ('' if ok else ' -> ' + repr(detail)))
    passed += ok
    failed += not ok


def final(uid, outcome, text, kind='reply'):
    return '[19:00:01][main] [bridge] CONVO [UTTERANCE_FINAL] uid=%s outcome=%s kind=%s turn=- ovl=- tts_text="%s" overlay_text="" reason=none' % (uid, outcome, kind, text)


def tag(**kw):
    return '[19:00:00] [FAILURE_REPLY] ' + json.dumps(kw, ensure_ascii=False)


lines = [
    final('u1', 'spoken', '今の質問、聞き取れた範囲では答えを持っていない。もう一度短く言って。'),
    final('u1', 'completed', '今の質問、聞き取れた範囲では答えを持っていない。もう一度短く言って。'),
    final('u2', 'spoken', '燃料は残り10周分。'),
    tag(failure_id='f1', cause='llm_refusal', route='llm', question='q', reply='ごめん、その答えは持ち合わせていないの。', utterance_id='u3'),
    final('u3', 'spoken', 'ごめん、その答えは持ち合わせていないの。'),
    final('u3', 'dropped_before_audible', 'ごめん、その答えは持ち合わせていないの。'),
    '[19:00:05] [FAILURE_FOLLOWUP] ' + json.dumps({'failure_id': 'f1', 'question': '次の考え'}, ensure_ascii=False),
    tag(failure_id='f2', cause='discarded', route='llm', question='q2', reply=None, utterance_id=None),
    '[19:00:06] [FAILURE_REPLY] {broken',
    final('u4', 'spoken', 'Copy! Sorry, I honestly do not have an answer right now.'),
]
rows = corpus.extract_failures(enumerate(lines, 1))
by = {(r['source'], r.get('failure_id') or r['utterance_id']): r for r in rows}
check('X1 タグの無い古い断り文を拾い、同じ読み上げは1件・最終結果を付ける',
      by.get(('text_match', 'u1'), {}).get('outcome') == 'completed' and by[('text_match', 'u1')]['cause'] == 'unclassified', rows)
check('X2 英語の断り文も拾う', ('text_match', 'u4') in by, list(by))
check('X3 普通の返答は拾わない', not any(r['utterance_id'] == 'u2' for r in rows), rows)
check('X4 構造タグは原因を保ち、再生結果（破棄）と後続の発話を結び付ける',
      by.get(('tag', 'f1'), {}).get('cause') == 'llm_refusal' and by[('tag', 'f1')]['outcome'] == 'dropped_before_audible'
      and by[('tag', 'f1')]['followups'] == [{'question': '次の考え', 'line': 7}], by.get(('tag', 'f1')))
check('X5 タグ済みの失敗を文面で二重に数えない', len(rows) == 4, [(r['source'], r.get('failure_id'), r['utterance_id']) for r in rows])
check('X6 読み上げの無い失敗（破棄）も残る／壊れた行で止まらない', ('tag', 'f2') in by and by[('tag', 'f2')]['outcome'] is None)
summary = corpus.build_corpus([])['summary']
check('X7 集計に件数と原因の欄がある', summary.get('failure_reply_count') == 0 and summary.get('failure_reply_causes') == {}, summary)

print('\n=== b314 failure extract: %d passed, %d failed ===' % (passed, failed))
raise SystemExit(1 if failed else 0)
