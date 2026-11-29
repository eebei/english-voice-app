'use strict';
// B314 Tool Use：返答の数値検査で、このレース・sessionのツール結果に実在する数値だけを「根拠あり」とする。
//   単位が違う数値、結果に無い数値は従来どおり止める。検査を外すのではなく、根拠のある数値を伏せてから同じ検査にかける。
//   意味（足りる／足りないの言い換え等）の正しさは照合できない。
(function (root) {
  const MAX = 4000;
  // header（base64のJSON）→ {sets, race_instance_id, session_num, valid_until_ms} / 不正・別レース・期限切れは null
  function parse(header, expect, now, decode) {
    if (typeof header !== 'string' || !header || header.length > MAX) return null;
    let o = null;
    try { o = JSON.parse(decode(header)); } catch (e) { return null; }
    if (!o || typeof o !== 'object' || !expect || o.race_instance_id !== expect.race_instance_id || o.session_num !== expect.session_num) return null;
    if (!(Number(o.valid_until_ms) >= Number(now))) return null;
    const sets = {};
    for (const k of ['litre', 'lap', 'sec', 'pos']) sets[k] = new Set((Array.isArray(o.numbers && o.numbers[k]) ? o.numbers[k] : []).slice(0, 400).map(String));
    return { sets, race_instance_id: o.race_instance_id, session_num: o.session_num, valid_until_ms: o.valid_until_ms, tools: Array.isArray(o.tools) ? o.tools.slice(0, 6) : [] };
  }
  function mask(text, evidence) {
    if (!evidence) return String(text || '');
    const has = (k, n) => evidence.sets[k].has(String(Number(n)));
    return String(text || '')
      .replace(/(\d+(?:\.\d+)?)(\s*)(周|ラップ|laps?\b)/gi, (m, n, s, u) => has('lap', n) ? '〓' + s + u : m)
      .replace(/(\d+(?:\.\d+)?)(\s*)(リットル|リッター|L(?![A-Za-z])|lit(?:er|re)s?\b)/gi, (m, n, s, u) => has('litre', n) ? '〓' + s + u : m)
      .replace(/(\d+(?:\.\d+)?)(\s*)(秒|seconds?\b)/gi, (m, n, s, u) => has('sec', n) ? '〓' + s + u : m)
      .replace(/\bP\s*(\d+)\b/gi, (m, n) => has('pos', n) ? '〓' : m)
      .replace(/(\d+)(\s*)(番手|位)/g, (m, n, s, u) => has('pos', n) ? '〓' + s + u : m);
  }
  // ツールを使う発話：仮定の燃料比較・番号で指した車のペース・給油設定の案。それ以外の会話は従来の経路のまま。
  const SCENARIO = /(?:もし|仮に|だとしたら|としたら|落とせたら|下げ(?:たら|れば|られたら)|上げ(?:たら|れば)|入れたら|積んだら|足したら|なら(?:足り|持|もつ|届|間に合)|場合は?(?:足り|持|もつ|届)|what if|suppose|if (?:i|we) )/i;
  const SCENARIO_TOPIC = /燃料|燃費|給油|リットル|リッター|\d\s*[LＬ](?![A-Za-z])|ゴールまで|fuel|burn|litre|liter|to the (?:finish|flag|end)/i;
  const CAR_NUMBER = /(?:\d{1,3}\s*番(?:の車|車|のマシン)|カーナンバー\s*\d{1,3}|[#＃]\s*\d{1,3}|car\s*(?:number\s*)?#?\d{1,3})/i;
  const PACE = /ペース|速[いさく]|遅[いさく]|タイム|ラップ|pace|lap time|faster|slower|quick/i;
  const PROPOSAL = /(?:給油|燃料)[^。]{0,8}(?:設定|セット)[^。]{0,6}(?:案|準備|考え|作)|(?:給油|燃料)の?(?:設定の?案|案)を?(?:作|準備|出)|(?:prepare|propose|draft)[^.]{0,20}(?:fuel|pit)[^.]{0,12}(?:setting|plan)?/i;
  function needsTool(text) {
    const t = String(text || '');
    return (SCENARIO.test(t) && SCENARIO_TOPIC.test(t)) || (CAR_NUMBER.test(t) && PACE.test(t)) || PROPOSAL.test(t);
  }
  const api = { parse, mask, needsTool };
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.PitwallToolEvidence = api;
})(typeof window !== 'undefined' ? window : globalThis);
