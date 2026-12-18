#!/usr/bin/env node
'use strict';
// 320 P-2：自車ピット後、同じ相手との前後を一度だけ伝える。
//   出所：12/18 Monza（OMORAY-bridge-debug-20261218-1452.log）15:38:05、比較予測が無く #3 の監視が own_pit_done で解除され、何も伝えなかった。
//   実 renderer.html の受信入口（telemetry_live）を通す。数値は推定。Bridge(python)・実音声・実機は含まない。
const H = require('./tests-fullrenderer-harness.js');
let pass = 0, fail = 0;
const ck = (name, ok, detail) => { if (ok) { pass++; console.log('✅ ' + name); } else { fail++; console.error('❌ ' + name + ' -> ' + JSON.stringify(detail === undefined ? null : detail).slice(0, 700)); } };
const RACE = 'sub:90826494';
const car = (i, rel, more) => Object.assign({ car_idx: i, car_number: String(i), name: 'Driver ' + i, class_pos: i, gap_s: rel, rel_gap_s: rel, on_pit: false }, more || {});

async function boot() {
  const h = H.boot({ root: __dirname });
  await h.sleep(300);
  h.enterRace({ race: RACE, track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020', carClass: 'GT3' });
  h.w.eval("globalThis.__said=[];const _am=addMsg;addMsg=function(r,t){if(r==='ai')__said.push(String(t));return _am.apply(this,arguments)}");
  let frame = 100;
  h.frame = async (lap, onPit, cars, extra) => {
    frame += 1;
    await h.live(Object.assign({ type: 'telemetry_live', lap, laps_total: 0, session_type: 'Race', on_track: true, on_pit_road: onPit,
      fuel: 20, position: 10, class_position: 10, competitors: cars, source_frame_sequence: frame, session_num: 2, race_instance_id: RACE }, extra || {}),
      { race: RACE, lap, fuel: 20, onPitRoad: onPit, session: (extra && extra.session_num) || 2 });
    await h.sleep(30);
  };
  return h;
}
const said = h => JSON.parse(h.w.eval('JSON.stringify(__said)'));
const reports = h => said(h).filter(t => /番(?:は|とは)|Car \d/.test(t) && /ピット後|After the stop/.test(t));
// 進入前に #3 が 2.1秒前（rel<0）→ ピット → 退出（lap 13）→ 1周後
async function visit(h, after, opts = {}) {
  await h.frame(12, false, [car(3, -2.1), car(14, 40)]);
  await h.frame(12, true, [car(3, -2.0), car(14, 40)]);
  if (opts.rivalPits) await h.frame(12, true, [car(3, -9, { on_pit: true, on_pit_frame: null }), car(14, 40)]);
  await h.frame(13, false, [car(3, after), car(14, 1.0)]);
}

(async () => {
  {
    const h = await boot();
    await visit(h, 6.0);
    ck('P2-1 退出直後の推定は伝えない', reports(h).length === 0, said(h));
    await h.frame(14, false, [car(3, 3.8), car(14, 1.0)]);
    const r = reports(h);
    ck('P2-2 退出から1周後に、同じ相手（#3）との前後と差を伝える（別の近い車 #14 ではない）', r.length === 1 && /3番は後ろ、差は3\.8秒/.test(r[0]) && /ピット前は前だった/.test(r[0]) && !/14番/.test(r[0]), r);
    await h.frame(14, false, [car(3, 3.9)]); await h.frame(15, false, [car(3, 3.9)]);
    ck('P2-3 一度だけ', reports(h).length === 1, reports(h));
    h.dom.window.close();
  }
  {
    const h = await boot();
    await visit(h, 30);
    await h.frame(14, false, [car(14, 1.0)]);                       // #3 が観測できない
    await h.frame(14, false, [car(3, null, { gap_s: 30 }), car(14, 1.0)]);
    await h.frame(14, false, [car(3, 25, { on_pit: true })]);      // ピットレーン上
    ck('P2-4 観測できない・相対秒差が無い・相手がピットレーンの間は言わない', reports(h).length === 0, reports(h));
    await h.frame(15, false, [car(3, -12.34)]);
    ck('P2-5 観測できた時点の新しい値で伝える', reports(h).length === 1 && /3番は前、差は12\.3秒/.test(reports(h)[0]), reports(h));
    h.dom.window.close();
  }
  {
    const h = await boot();
    await visit(h, 30);
    await h.frame(19, false, [car(3, 4)]);
    ck('P2-6 5周を超えて観測できなければ破棄して言わない', reports(h).length === 0, reports(h));
    h.dom.window.close();
  }
  {
    const h = await boot();
    await visit(h, 4);
    await h.frame(14, false, [car(3, 4)], { session_num: 3 });
    ck('P2-7 セッションが変われば持ち越さない', reports(h).length === 0, reports(h));
    h.dom.window.close();
  }
  {
    const h = await boot();
    await visit(h, 4);
    await h.frame(14, false, [car(3, 4, { car_number: '33' })]);
    ck('P2-8 同じ car_idx でも車番が違えば言わない', reports(h).length === 0, reports(h));
    h.dom.window.close();
  }
  {
    const h = await boot();
    await visit(h, 4);
    await h.frame(14, false, [car(3, 4)], { session_type: 'Practice' });
    ck('P2-9 練習では言わない', reports(h).length === 0, reports(h));
    h.dom.window.close();
  }
  {
    const h = await boot();
    h.ev("globalThis.__pre=null;const _s=speak;speak=function(x,o){if(o&&o.kind==='pit_return')__pre=o.precheck;return _s.apply(this,arguments)}");
    await visit(h, 4); await h.frame(14, false, [car(3, 3.8)]);
    const now = h.ev('__pre&&__pre()');
    await h.frame(14, false, [car(3, -0.9)]);
    ck('P2-10 再生が遅れて前後・秒差が変わったら読まない（再生前確認）', now === true && h.ev('__pre()') === false, { now });
    h.dom.window.close();
  }
  {
    const h = await boot();
    await visit(h, 4);
    await h.frame(14, false, [car(3, 4, { on_pit: null })]);
    await h.frame(14, false, [car(3, 4, { car_number: null })]);
    ck('P2-11 合流が未確認（ピット状態が不明）・車番が取れない間は言わない', reports(h).length === 0, reports(h));
    await h.frame(14, false, [car(3, 4)]);
    ck('P2-11b 確認できた時点で一度だけ', reports(h).length === 1, reports(h));
    h.dom.window.close();
  }
  {
    const h = await boot();
    h.ev("globalThis.__pre=null;const _s=speak;speak=function(x,o){if(o&&o.kind==='pit_return')__pre=o.precheck;return _s.apply(this,arguments)}");
    await visit(h, 4); await h.frame(14, false, [car(3, 3.8)]);
    ck('P2-12 受信が止まって古くなったGAPは再生前に捨てる', h.ev('__pre()') === true && h.ev('(()=>{const n=Date.now;Date.now=()=>n()+3500;const r=__pre();Date.now=n;return r})()') === false);
    h.dom.window.close();
  }
  console.log(`B320 pit return: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
