'use strict';
// B314 Tool Use：返答の数値検査で、このレース・sessionのツール結果に実在する数値だけを「根拠あり」とする。
//   単位が違う数値、結果に無い数値は従来どおり止める。検査を外すのではなく、根拠のある数値を伏せてから同じ検査にかける。
//   意味（足りる／足りないの言い換え等）の正しさは照合できない。
(function (root) {
  const MAX = 16000;
  // header（base64のJSON）→ {sets, race_instance_id, session_num, valid_until_ms} / 不正・別レース・期限切れは null
  function parse(header, expect, now, decode) {
    if (typeof header !== 'string' || !header || header.length > MAX) return null;
    let o = null;
    try { o = JSON.parse(decode(header)); } catch (e) { return null; }
    if (!o || typeof o !== 'object' || !expect || o.race_instance_id !== expect.race_instance_id || o.session_num !== expect.session_num) return null;
    if (!(Number(o.valid_until_ms) >= Number(now))) return null;
    const sets = {};
    for (const k of ['litre', 'lap', 'sec', 'pos']) sets[k] = new Set((Array.isArray(o.numbers && o.numbers[k]) ? o.numbers[k] : []).slice(0, 400).map(String));
    return { sets, race_instance_id: o.race_instance_id, session_num: o.session_num, valid_until_ms: o.valid_until_ms, tools: Array.isArray(o.tools) ? o.tools.slice(0, 6) : [],
      summary: typeof o.summary === 'string' && o.summary ? o.summary.slice(0, 240) : null };   // 返答を止める時に、代わりに話すツール結果の短い返答
  }
  function mask(text, evidence) {
    if (!evidence) return String(text || '');
    const has = (k, n) => evidence.sets[k].has(String(Number(n)));
    return String(text || '')
      // 数値の主張ではない言い回し（単位の「1周あたり」、直近の1周）
      .replace(/[1１一]\s*(周|ラップ)(?=あたり|当たり|につき|ごと|毎)/g, '〓$1')
      .replace(/(直近(?:の)?)\s*[1１一]\s*(周|ラップ)/g, '$1〓$2')
      // ラップタイムの表記（1:32.0／1分32.0秒）は秒に直して照合する
      .replace(/\b(\d+):(\d{2}(?:\.\d+)?)\b/g, (m, a, b) => has('sec', Math.round((Number(a) * 60 + Number(b)) * 1000) / 1000) ? '〓' : m)
      .replace(/(\d+)\s*分\s*(\d+(?:\.\d+)?)\s*秒/g, (m, a, b) => has('sec', Math.round((Number(a) * 60 + Number(b)) * 1000) / 1000) ? '〓' : m)
      .replace(/(\d+(?:\.\d+)?)(\s*)(周|ラップ|laps?\b)/gi, (m, n, s, u) => has('lap', n) ? '〓' + s + u : m)
      .replace(/(\d+(?:\.\d+)?)(\s*)(リットル|リッター|L(?![A-Za-z])|lit(?:er|re)s?\b)/gi, (m, n, s, u) => has('litre', n) ? '〓' + s + u : m)
      .replace(/(\d+(?:\.\d+)?)(\s*)(秒|seconds?\b)/gi, (m, n, s, u) => has('sec', n) ? '〓' + s + u : m)
      .replace(/\bP\s*(\d+)\b/gi, (m, n) => has('pos', n) ? '〓' : m)
      .replace(/(\d+)(\s*)(番手|位)/g, (m, n, s, u) => has('pos', n) ? '〓' + s + u : m);
  }
  // ツールを使う発話：**仮定の中身がある**燃料比較・番号で指した車のペース・給油設定の案。
  //   「もしもし」「もしかして」や現在値の質問は対象にしない（端末内の即答のまま）。
  const IF_WORD = /(?<!もし)もし(?!もし|かして|かすると|かしたら|や)|仮に|仮定で|だとしたら|としたら|what if|suppose|\bif (?:i|we)\b/i;
  // 変える操作の条件形（落とせたら・下げれば・入れたら・足したら…）
  const CHANGE = /(?:落と(?:せ|し)(?:たら|れば)|落とせば|下げ(?:たら|れば|られたら|られれば|ると)|上げ(?:たら|れば|ると)|抑え(?:たら|れば|られたら|られれば|ると)|節約(?:したら|できたら|すれば|できれば|すると)|減ら(?:したら|せたら|せば|すと)|増や(?:したら|せば|すと)|入れ(?:たら|れば)|積(?:んだら|めば)|足し(?:たら|れば|ても)|足せば)/;
  const CHANGE_EN = /\b(?:if (?:i|we)|what if|suppose)\b[^.?!]{0,40}\b(?:sav|add|use|cut|lift|drop|reduc|put|take)/i;
  // 量の数値（燃料・燃費の仮定になる数）。周回・車番・順位・時間の数は量ではない。
  const AMOUNT = /\d+(?:\.\d+)?(?![\d.])(?!\s*(?:周|ラップ|番|秒|分|位|回|laps?\b))/i;
  // 数値＋仮定の形（「2.0Lにしたら」「3L足りない場合」「2.2だったら」）
  const NUMBER_IF = /\d+(?:\.\d+)?(?![\d.])\s*(?:L|Ｌ|リットル|リッター|%|パーセント|割)?(?!\s*(?:周|ラップ|番|秒|分|位|回))[^。？?0-9]{0,10}?(?:にしたら|にすれば|にできたら|にできれば|だったら|だとしたら|だと|なら|場合|としたら|で走ったら|で走れば)/;
  const SCENARIO_TOPIC = /燃料|燃費|給油|リットル|リッター|\d\s*[LＬ](?![A-Za-z])|ゴールまで|fuel|burn|litre|liter|to the (?:finish|flag|end)/i;
  const CAR_NUMBER = /(?:\d{1,3}\s*番(?:の車|車|のマシン)|カーナンバー\s*\d{1,3}|[#＃]\s*\d{1,3}|car\s*(?:number\s*)?#?\d{1,3})/i;
  const PACE = /ペース|速[いさく]|遅[いさく]|タイム|ラップ|pace|lap time|faster|slower|quick/i;
  const PROPOSAL = /(?:給油|燃料)[^。]{0,8}(?:設定|セット)[^。]{0,6}(?:案|準備|考え|作)|(?:給油|燃料)の?(?:設定の?案|案)を?(?:作|準備|出)|(?:prepare|propose|draft)[^.]{0,20}(?:fuel|pit)[^.]{0,12}(?:setting|plan)?/i;
  // 仮定の中身（量の数値）がある時だけ道具。数値の無い問いは、端末内の現在値の即答のまま。
  function scenario(t) {
    const n = t.normalize('NFKC');
    if (!SCENARIO_TOPIC.test(n) || !AMOUNT.test(n)) return false;
    if (CHANGE.test(n) || CHANGE_EN.test(n) || IF_WORD.test(n)) return true;
    return NUMBER_IF.test(n) && !/今の|現在の|このまま|いまの/.test(n);
  }
  // 2026-11-30 Owner確定：Tool Useは315へ（取消ではなく延期）。314では入口（Desktop 3か所・server 1か所）を止める。判定のコードは残す。
  const TOOL_USE_ENABLED = false;
  function needsTool(text) {
    if (!TOOL_USE_ENABLED) return false;
    const t = String(text || '');
    return scenario(t) || (CAR_NUMBER.test(t) && PACE.test(t)) || PROPOSAL.test(t);
  }
  // 仮定の相談（直前の回答への異議として扱わない）。疑問符が無くても同じ。
  function isHypothetical(text) {
    const t = String(text || '');
    return IF_WORD.test(t) || CHANGE.test(t) || scenario(t);
  }
  const api = { parse, mask, needsTool, isHypothetical };
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.PitwallToolEvidence = api;
})(typeof window !== 'undefined' ? window : globalThis);
