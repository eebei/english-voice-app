// 322（321実走ケース）：「雨が降ってきたけどタイヤ交換した方がいい？」「タイヤ交換はまだいらないよね？」は、
//   タイヤ交換の相談。天候の照会（路面温度の読み上げ）でも、直前の発話への訂正（「さっきのタイヤの話は取り消す」）でもない。
//   ここでは相談かどうかだけを判定し、会話（戦略相談）へ回すために使う。明示的な否定・訂正語がある発話は相談にしない。
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.PitwallTyreConsult = factory();
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';
  const TOPIC = /タイヤ|ウェット|レイン|スリック|\btyres?\b|\btires?\b|\bwets?\b|\bslicks?\b|\bintermediates?\b/i;
  const CHANGE = /交換|替え|替わ|換え|変え|チェンジ|履き替|入れ替|に(?:する|したら|して|しよう)|(?:change|switch|swap|put on|go (?:to|on)|pit for)\b/i;
  const ASKING = /[？?]\s*$|方がいい|べき|いつ|どう(?:かな|する|だろう|思う)?|相談|(?:か|かな|かい|の|よね|でしょ|でしょう|だろう|ない)\s*$|\bshould\b|\bwhen\b|\bwhat do you think\b|\bis it time\b|\bdo (?:we|i) need\b/i;
  // 明示的な訂正・取り消し（これがあれば相談ではなく、直前の発話への訂正として扱う）。
  const HARD_CORRECTION = /いや[、,]|違う|ちがう|じゃなくて|ではなく|そうじゃ|むしろ|取り消|撤回|言ってない|言わなかった|\bno[, ]|\bwrong\b|\bnot what\b|\bthat'?s not\b/i;
  function isTyreChangeConsultation(text) {
    const s = String(text || '').trim();
    if (!s) return false;
    return TOPIC.test(s) && CHANGE.test(s) && ASKING.test(s) && !HARD_CORRECTION.test(s);
  }
  return { isTyreChangeConsultation };
}));
