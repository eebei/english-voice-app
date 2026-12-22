#!/usr/bin/env node
'use strict';
// 322（Owner採用 12/22）：車番は音声出力の境界で「4号車」／“car four”にそろえる。画面・履歴は #4 のまま。
const H = require('./tests-fullrenderer-harness.js');
const C = require('./desktop/car-number-speech.js');
let pass = 0, fail = 0;
const ck = (n, ok, d) => { console.log((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 500))); ok ? pass++ : fail++; };

ck('C1 日本語：#N／＃N／車番N は「N号車」', C.forSpeech('後ろ#15、前＃４、車番7。', 'ja-JP') === '後ろ15号車、前4号車、7号車。', C.forSpeech('後ろ#15、前＃４、車番7。', 'ja-JP'));
ck('C2 日本語：先頭ゼロの桁を保つ', C.forSpeech('#04が来る', 'ja-JP') === '04号車が来る');
ck('C3 周回・順位・秒差・Pの数は変えない', C.forSpeech('P4、12周目、3.2秒、1分30秒、4番手', 'ja-JP') === 'P4、12周目、3.2秒、1分30秒、4番手' && C.forSpeech('P4, lap 12, 3.2 seconds', 'en-US') === 'P4, lap 12, 3.2 seconds');
ck('C4 すでに「N号車」の書き方は二重にしない', C.forSpeech('15号車と#4号車', 'ja-JP') === '15号車と4号車');
ck('C5 英語：#N／car N は “car four”（1〜99は数の読み、先頭ゼロと3桁は1桁ずつ）', C.forSpeech('Behind, #4 and car 15, #04, #123, #99.', 'en-GB') === 'Behind, car four and car fifteen, car zero four, car one two three, car ninety-nine.', C.forSpeech('Behind, #4 and car 15, #04, #123, #99.', 'en-GB'));
ck('C6 英語：文頭の Car は大文字のまま／ “car #4” は二重にしない', C.forSpeech('Car #4 is close. Car 7 too.', 'en-US') === 'Car four is close. Car seven too.', C.forSpeech('Car #4 is close. Car 7 too.', 'en-US'));
ck('C7 日英以外の言語は変えない／英数字の一部の # は変えない', C.forSpeech('#15', 'de-DE') === '#15' && C.forSpeech('C#4', 'ja-JP') === 'C#4' && C.forSpeech('abc#4', 'en-US') === 'abc#4');

(async () => {
  const h = H.boot({ root: __dirname, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok-u1' }, user: { id: 'u1', isMember: true, displayName: 'T' } });
  await h.sleep(300);
  const settle = async () => { for (let i = 0; i < 4; i++) { await h.sleep(60); for (const a of h.state.audios) { try { a.finish(); } catch (e) {} } } };
  const ttsTexts = () => h.state.tts.map(t => { try { return JSON.parse(t.init.body).text; } catch { return null; } });
  h.enterRace({ race: 'sub:1', track: 'Monza', car: 'Mercedes-AMG GT3 2020' }); h.set('voiceOn', true);
  // 実の音声経路：後方予報・GAP・他車ピット・会話返答はどれも speak() を通る。
  const lines = ['後ろ#15、3秒圏まで約1.5周の見込み。', '前#4、差は3.2秒。', '#7がピットに入った。', '了解、車番04の件。'];
  for (const t of lines) { h.ev(`addMsg('ai',${JSON.stringify(t)});pushMsg({role:'assistant',content:${JSON.stringify(t)}});speak(${JSON.stringify(t)},{prio:SPEAK_PRIO.P3_STRATEGY,kind:'rear_rival_notice'})`); await settle(); }
  const said = ttsTexts();
  ck('R1 実renderer(JA)：TTSに渡る本文は「N号車」（文頭の #7 も見出し記法で消えない）', said.some(t => /後ろ15号車、3秒圏/.test(t || '')) && said.some(t => /前4号車/.test(t || '')) && said.some(t => /7号車がピット/.test(t || '')) && said.every(t => !/#/.test(t || '')), said);
  ck('R2 実renderer(JA)：先頭ゼロは桁を保つ（車番04は変換しない書き方のまま）', said.some(t => /車番04の件/.test(t || '')) || said.some(t => /04号車の件/.test(t || '')), said);
  const shown = h.ev('JSON.stringify(messages.filter(m=>m.role==="assistant").map(m=>m.content))');
  ck('R3 実renderer：履歴は #15 の表記のまま', /#15/.test(shown) && /#4/.test(shown) && /#7/.test(shown) && !/号車/.test(shown.replace(/\\u[0-9a-f]{4}/g, '')), shown);
  h.set('sel', 'James'); h.state.tts.length = 0;
  h.ev(`speak('Behind, #15. Car #4 is 3.2 seconds back, lap 12.',{prio:SPEAK_PRIO.P3_STRATEGY,kind:'rear_rival_notice'})`); await settle();
  const en = ttsTexts();
  ck('R4 実renderer(EN)：TTS本文は “car fifteen / car four”、周回の数は変えない', en.some(t => /Behind, car fifteen\. Car four is 3\.2 seconds back, lap 12\./.test(t || '')), en);
  // 検査Claude先行反証(39dad44)の回帰：小数・「#4番」・「#4号車」・見出し
{
  const C = require('./desktop/car-number-speech.js');
  const eq = (n, a, b) => ck(n, a === b, a);
  eq('X1 英語の小数は車番にしない', C.forSpeech('The car 1.5 seconds behind', 'en-GB'), 'The car 1.5 seconds behind');
  eq('X2 日本語「#4番の車」→「4号車の車」', C.forSpeech('#4番の車', 'ja-JP'), '4号車の車');
  eq('X3 日本語「#4号車」の#を残さない', C.forSpeech('#4号車が前', 'ja-JP'), '4号車が前');
  eq('X4 見出し「# 2周目」「## 1.」は車番にしない', C.forSpeech('# 2周目', 'ja-JP') + '|' + C.forSpeech('## 1. まとめ', 'ja-JP'), '# 2周目|## 1. まとめ');
}
console.log(`B322 car number speech: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
