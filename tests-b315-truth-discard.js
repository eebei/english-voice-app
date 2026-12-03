#!/usr/bin/env node
'use strict';
// Build 315（Monza 12/3 #7・#9・#19）：未確認の数値がある返答でも、その手前の文は捨てない。未確認の数値は話さない。
const H = require('./tests-fullrenderer-harness.js');
let pass = 0, fail = 0;
const check = (label, ok, detail) => {
  (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + label + (ok || detail === undefined ? '' : '  -> ' + JSON.stringify(detail)));
  ok ? pass++ : fail++;
};
const DEAD = /持ち合わせていない/;

async function turn(question, reply) {
  const h = H.boot({ chat: () => ({ text: reply }) });
  await h.sleep(300);
  h.enterRace({ track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
  await h.say(question);
  await h.sleep(250);
  for (let i = 0; i < 6; i++) { h.state.audios.forEach(a => a.finish()); await h.sleep(40); }
  const tts = h.state.tts.map(t => { try { const b = JSON.parse(t.init.body); return b.text || (b.input && b.input.text) || ''; } catch { return ''; } }).join('|');
  const blocked = h.diag(/TELEMETRY_TRUTH_GATE/).length;
  const history = h.w.eval('JSON.stringify((typeof ctx!=="undefined"&&ctx.messages)||[])');
  h.dom.window.close();
  return { tts, blocked, history };
}

(async () => {
  const a = await turn('ちょっと考えるわ。この周じゃなくて他の周にする？', 'わかった。今のプランは一度保留にしよう。直前車は2.5秒先行、直後は5.8秒後ろ。');
  check('#19 数値の手前の文は返す・行き詰まり文にしない', a.blocked === 1 && /今のプランは一度保留にしよう/.test(a.tts) && !DEAD.test(a.tts), a);
  check('#19 未確認の秒差は話さない', !/2\.5秒|5\.8秒/.test(a.tts), a.tts);
  const b = await turn('このレースがタイムレースだって知ってる？', 'このセッションは予選だね。決勝はこの後。35分のレースだよ。大丈夫。');
  check('#9 手前の2文を返し、数値の文とその後ろは話さない', /予選だね/.test(b.tts) && /決勝はこの後/.test(b.tts) && !/35分|大丈夫/.test(b.tts), b.tts);
  const c = await turn('俺わかるよ。6番手、今のところ。', '了解、P6ね。');
  check('#7 本人の順位の申告に行き詰まり文を返さない', c.blocked === 1 && /了解/.test(c.tts) && !DEAD.test(c.tts) && !/P6/.test(c.tts), c.tts);
  const d = await turn('何か反省点はある？', 'P5だったね。次はもっと上へ。');
  check('手前に文が無い問いは、従来どおり未確認の数値を話さない', !/P5/.test(d.tts) && d.tts.length > 0, d.tts);
  console.log(`\n=== b315 truth discard: ${pass} passed, ${fail} failed ===`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
