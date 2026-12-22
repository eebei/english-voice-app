// 322（Owner採用 12/22）：車番の音声表記を、音声出力の境界で1か所にそろえる。
//   画面・履歴は「#4」のまま。声に出す時だけ、日本語は「4号車」、英語は “car four”。
//   車番として確定した書き方（#N／＃N／車番N／car N）だけを変換し、周回・順位・秒差などの数は変えない。
//   先頭ゼロ付き（#04）は桁を保つ（日本語「04号車」、英語 “car zero four”）。日英以外の言語は変えない。
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.PitwallCarNumberSpeech = factory();
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';
  const ONES = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven', 'twelve', 'thirteen', 'fourteen', 'fifteen', 'sixteen', 'seventeen', 'eighteen', 'nineteen'];
  const TENS = ['', '', 'twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety'];
  const ascii = s => String(s).replace(/[０-９]/g, d => String.fromCharCode(d.charCodeAt(0) - 0xfee0));
  // 1〜99は数の読み、それ以外（先頭ゼロ・3桁以上）は1桁ずつ読む。
  function englishWords(digits) {
    const d = ascii(digits);
    if (/^[1-9]\d?$/.test(d)) {
      const n = Number(d);
      return n < 20 ? ONES[n] : TENS[Math.floor(n / 10)] + (n % 10 ? '-' + ONES[n % 10] : '');
    }
    return d.split('').map(c => ONES[Number(c)]).join(' ');
  }
  const START = '(?<![A-Za-z0-9０-９#＃])';
  const NUM = '([0-9０-９]{1,4})(?![0-9０-９])(?![.,．，][0-9０-９])';
  function forSpeech(text, lang) {
    if (text === null || text === undefined || text === '') return text;
    const l = String(lang || '').toLowerCase();
    let s = String(text);
    if (l.startsWith('ja')) {
      return s
        .replace(new RegExp(START + '[#＃]' + NUM + '(?:\\s*号車|\\s*号|番(?![号目手台]))?', 'g'), (_, n) => ascii(n) + '号車')
        .replace(new RegExp('車番\\s*[#＃]?\\s*' + NUM + '(?:\\s*号車|\\s*号)?', 'g'), (_, n) => ascii(n) + '号車');
    }
    if (l.startsWith('en')) {
      return s
        .replace(new RegExp(START + '([Cc])ar\\s*[#＃]?\\s*' + NUM, 'g'), (_, c, n) => c + 'ar ' + englishWords(n))
        .replace(new RegExp(START + '[#＃]' + NUM, 'g'), (_, n) => 'car ' + englishWords(n));
    }
    return s;
  }
  return { forSpeech, englishWords };
}));
