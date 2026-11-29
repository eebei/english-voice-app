'use strict';
// B314 Owner 2026-11-29：行き詰まった時の返しと、失敗した返答の構造タグ。
//   検知は「学習した／直した」ではない。解析で抜き出して原因を調べるための記録。
(function (root) {
  // 返答の文面から拾う（構造タグが無い経路・古いログ用）。解析側（analyze_debug_corpus.py）と同じ意味にする。
  const TEXT = /答えを持っていない|持ち合わせて(?:い)?ない|回答(?:は|を)?でき(?:ない|ません)|答え(?:られない|られません|を出せ(?:ない|ません|なかった)|を出し切れなかった)|もう一(?:度|回)(?:短く)?(?:聞いて|言って|お願い)|聞き取れた範囲|don'?t have (?:that|an) answer|do not have an answer|can(?:not|'t) answer|(?:say|ask) (?:it|that|me) again/i;
  const CAUSES = ['no_answer', 'missing_data', 'discarded', 'llm_refusal', 'unresolved_intent', 'transport'];
  // Owner承認の例（逐語固定ではない）をLUNAの自然な標準語にしたもの。答えも代案も出せない時だけ使う。
  function deadEnd(lang) {
    return lang === 'en'
      ? "Copy! Sorry, I honestly don't have that answer right now. Any other ideas?"
      : 'Copy！申し訳ないけど、正直その回答は今は持ち合わせていないの。他の考えはある？';
  }
  let seq = 0;
  function record(input) {
    const i = input || {};
    return {
      failure_id: 'f' + (++seq) + '-' + String(i.at || Date.now()),
      cause: CAUSES.includes(i.cause) ? i.cause : 'no_answer',
      route: String(i.route || 'unknown'), reason: i.reason ? String(i.reason).slice(0, 80) : null,
      turn_id: i.turn_id ?? null, input_id: i.input_id ?? null, capture_id: i.capture_id ?? null,
      race_instance_id: i.race_instance_id ?? null, session_num: Number.isInteger(i.session_num) ? i.session_num : null,
      question: String(i.question || '').slice(0, 160), reply: i.reply ? String(i.reply).slice(0, 160) : null,
      utterance_id: i.utterance_id ?? null,
    };
  }
  // 失敗の直後に同じレースで来た次の発話を結び付ける（修復の確認材料）。10分を超えたら結ばない。
  function followUp(previous, input) {
    const i = input || {};
    if (!previous || previous.followed) return null;
    if (previous.race_instance_id !== (i.race_instance_id ?? null) || previous.session_num !== (Number.isInteger(i.session_num) ? i.session_num : null)) return null;
    if (!(Number(i.at) - Number(previous.at) <= 600000)) return null;
    return { failure_id: previous.failure_id, cause: previous.cause, question: String(i.question || '').slice(0, 160) };
  }
  const matches = text => TEXT.test(String(text || ''));
  const api = { deadEnd, record, followUp, matches, CAUSES };
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.PitwallFailureReply = api;
})(typeof window !== 'undefined' ? window : globalThis);
