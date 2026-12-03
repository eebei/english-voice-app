(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.PitwallPitVoiceCommand = api;
}(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  // 315：音声のピット設定。ここは聞き取りと文面だけ。送信は復唱とDriverの明示承認の後。
  const PENDING_MS = 20000;
  const ASKING = /[?？]|足り|必要|どう|べき|かな|何|いくら|教えて|should|enough|how/i;

  function digits(t) { return String(t || '').replace(/[０-９]/g, c => String.fromCharCode(c.charCodeAt(0) - 0xFEE0)); }

  function parse(text) {
    const t = digits(text).trim();
    if (!t || ASKING.test(t)) return null;
    if (/タイヤ.{0,6}(?:交換)?(?:は)?(?:なし|しない|やめ|不要|いらない|オフ|外して)|no tyres?\b|no tires?\b/i.test(t)) return { action: 'tyres_off' };
    if (/タイヤ(?:を)?(?:4本|四本|全部|全輪)?(?:を)?(?:交換(?:して|する|で|オン|を入れて)|換えて|替えて)|change (?:all )?(?:four )?(?:tyres|tires)/i.test(t)
      && !/レイン|ウェット|ドライ|rain|wet|dry/i.test(t)) return { action: 'tyres_on' };
    // 「給油なし」はレース規則（必須給油）の話と区別できないので、設定の操作だと分かる言い方だけを取る。
    if (/(?:給油|燃料)(?:の)?(?:設定|チェック)(?:を)?(?:オフ|なし|解除|外して|キャンセル)|(?:clear|uncheck) (?:the )?fuel/i.test(t)) return { action: 'clear_fuel' };
    const m = t.match(/(?:給油|燃料)(?:の設定)?(?:を|は)?\s*(\d{1,3})\s*(?:L|ℓ|リットル|リッター|リッタ)\s*(?:追加|入れて|にして|に設定|設定して|セット)/i)
      || t.match(/(\d{1,3})\s*(?:L|ℓ|リットル|リッター)\s*(?:給油して|給油に設定|給油をセット|燃料を入れて)/i)
      || t.match(/(?:set|add) fuel (?:to )?(\d{1,3})\s*(?:l\b|litres?|liters?)/i);
    if (m) { const litres = Number(m[1]); return litres >= 1 && litres <= 200 ? { action: 'set_fuel', litres } : null; }
    return null;
  }

  function toggle(text) {
    if (/音声ピット操作(?:の)?(?:テスト)?(?:を)?(?:有効|オン)/.test(text) || /enable voice pit control/i.test(text)) return true;
    if (/音声ピット操作(?:の)?(?:テスト)?(?:を)?(?:無効|オフ|停止)/.test(text) || /disable voice pit control/i.test(text)) return false;
    return null;
  }

  function describe(c, jp) {
    if (c.action === 'set_fuel') return jp ? '給油を' + c.litres + 'リットルに設定' : 'set fuel to ' + c.litres + ' litres';
    if (c.action === 'clear_fuel') return jp ? '給油なしに設定' : 'turn refuelling off';
    if (c.action === 'tyres_on') return jp ? 'タイヤ4本交換に設定' : 'select four new tyres';
    return jp ? 'タイヤ交換なしに設定' : 'clear the tyre change';
  }

  function readback(c, jp) { return jp ? describe(c, true) + 'する。実行していい？' : 'I will ' + describe(c, false) + '. Shall I do it?'; }

  /** 保留中の依頼への返事。bare な「はい」は、他の確認が重なっていない時だけ承認にする。 */
  function approval(text, otherPending) {
    const t = String(text || '').trim();
    if (/^(?:実行(?:して)?|ピット(?:設定)?(?:を)?実行(?:して)?|給油(?:設定)?(?:を)?実行(?:して)?|execute|do it)[。.!！]?$/i.test(t)) return 'yes';
    if (/^(?:いいえ|違う|ちがう|やめて|やめる|キャンセル|取り消し|no|cancel)[。.!！]?$/i.test(t)) return 'no';
    if (/^(?:はい|お願い|オーケー|OK|yes)[。.!！]?$/i.test(t)) return otherPending ? 'ambiguous' : 'yes';
    return null;
  }

  function resultLine(c, result, jp) {
    if (result === 'confirmed') return jp ? '設定の読み戻しを確認した。' + describe(c, true) + '済み。' : 'Confirmed on readback: ' + describe(c, false) + '.';
    if (result === 'unsupported') return jp ? 'この環境ではピット設定を送れない。ブラックボックスで変えて。' : 'I cannot send pit settings here. Change it in the black box.';
    if (result === 'rejected') return jp ? '設定は送っていない。もう一度頼んで。' : 'Nothing was sent. Please ask again.';
    return jp ? '設定を確認できない。ブラックボックスを見て。' : 'I cannot confirm the setting. Check the black box.';
  }

  return { PENDING_MS, parse, toggle, describe, readback, approval, resultLine };
}));
