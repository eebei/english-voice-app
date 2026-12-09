#!/usr/bin/env node
'use strict';
// 318 会話：12/7 Monza の実走原文（Bridge debug log、pitwall-local-evidence/b318-field-20261207/）から固定した失敗入力。
// 実 renderer.html・実 local-intent-router.js の入口を通す。Bridge(python)・実LLM・実音声・実機は含まない。
// 入力の数値は原文の症状を再現する推定値（原文はテレメトリの全項目を保存していない）。
const H = require('./tests-fullrenderer-harness.js');
let pass = 0, fail = 0;
const ck = (name, ok, detail) => { if (ok) { pass++; console.log('✅ ' + name); } else { fail++; console.error('❌ ' + name + ' -> ' + JSON.stringify(detail === undefined ? null : detail).slice(0, 700)); } };
const RACE = 'sub:90654024';
async function boot(extra = {}) {
  const h = H.boot({ chat: () => ({ text: 'LLM-REPLY。' }) });
  await h.sleep(300);
  h.enterRace({ race: RACE, track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020', carClass: 'GT3' });
  h.w.eval('globalThis.__said=[];const _am=addMsg;addMsg=function(r,t){if(r===\'ai\')__said.push(String(t));return _am.apply(this,arguments)}');
  await h.live(Object.assign({ type: 'telemetry_live', lap: 17, laps_total: 21, fuel: 21.4, session_type: 'Race', on_track: true, on_pit_road: false, position: 39, class_position: 30, gap_ahead: 39.39, gap_behind: null }, extra), { race: RACE, lap: 17 });
  return h;
}
const said = h => JSON.parse(h.w.eval('JSON.stringify(__said)'));
async function ask(h, text) { const b = said(h).length, c = h.state.chats.length; await h.say(text); await h.sleep(80); return { text: said(h).slice(b).join(' / '), chatCalls: h.state.chats.length - c }; }

(async () => {
  // C-1：実走 54603–54606行。同クラスの遠い車のF2差（755.6秒）を「GTPの後方」として答えた
  {
    const h = await boot({ competitors: [{ car_idx: 12, car_number: '19', class_pos: 40, gap_s: 755.6 }, { car_idx: 3, car_number: '5', class_pos: 29, gap_s: -39.4 }], faster_behind: [] });
    const r = await ask(h, '今も GDP きてます。');
    ck('C-1a 速いクラスが観測されていない時、同クラスの遠い車の秒差（755.6）を答えない', !/755|#19/.test(r.text), r);
    ck('C-1b 数を作らず「確定できない」と言う', /確定できない|観測できない|見えていない/.test(r.text), r);
    h.dom.window.close();
  }
  // C-1c：速いクラスが実測されている時は、圏内（6秒／2秒）か「後方接近」。小数の秒差は読まず、遠い値は採らない
  for (const [label, fb, want] of [['5.2秒→6秒圏内', [{ car_idx: 40, class_name: 'GTP', gap_s: 5.2, closing: true }], /GTP、後方6秒以内/], ['1.8秒→2秒圏内', [{ car_idx: 40, class_name: 'GTP', gap_s: 1.8, closing: true }], /GTP、後方2秒以内/],
    ['8秒→後方接近', [{ car_idx: 40, class_name: 'GTP', gap_s: 8, closing: true }], /GTP、後方接近/], ['closing偽の20秒は「接近」と言わない', [{ car_idx: 40, class_name: 'GTP', gap_s: 20, closing: false }], /確定できない/], ['closing偽の5秒は圏内だけ言い接近と言わない', [{ car_idx: 40, class_name: 'GTP', gap_s: 5, closing: false }], /GTP、後方6秒以内。詰めてはいない/], ['closing偽の1.5秒も同様', [{ car_idx: 40, class_name: 'GTP', gap_s: 1.5, closing: false }], /GTP、後方2秒以内。詰めてはいない/], ['closingが無い（不明）の20秒', [{ car_idx: 40, class_name: 'GTP', gap_s: 20 }], /確定できない/], ['755.6秒は採らない', [{ car_idx: 40, class_name: 'GTP', gap_s: 755.6, closing: false }], /確定できない/]]) {
    const h = await boot({ faster_behind: fb, competitors: [] });
    const r = await ask(h, 'GTP来てる？');
    ck('C-1c ' + label, want.test(r.text) && !/\d\.\d/.test(r.text) && !/755/.test(r.text) && (!/closing偽|不明/.test(label) || !/後方接近/.test(r.text)), r);
    h.dom.window.close();
  }
  console.log(`B318 field repro: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})();
