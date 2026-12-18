#!/usr/bin/env node
'use strict';
// 320 統合：同じ画面で、P-2の通知（途中経過・進入・復帰）が出たまま、Q-1の車番ペース質問が車番3に答える。
//   出所：12/18 Monza（OMORAY-bridge-debug-20261218-1452.log）15:38:05、比較予測が無く #3 の監視が解除され何も伝えなかった。
//   実 renderer.html の受信入口（telemetry_live）を通す。数値は推定。Bridge(python)・実音声・実機は含まない。
const H = require('./tests-fullrenderer-harness.js');
const F = require('./desktop/field-snapshot.js');
let seq = 0;
const fieldCar = (i, no, ll) => ({ i, no: String(no), c: 1, r: 'car', p: i + 1, cp: i + 1, l: 14, lc: 13, d: 0.4, f2: 0, est: 0, ll, pit: 0, s: 3, st: 'ok' });
function snap(cars) {
  const s = { type: 'field_snapshot', schema_version: 1, seq: ++seq, race_instance_id: 'sub:90826494', session_num: 2, bridge_process_epoch: 'epoch-a',
    source_frame_sequence: seq, session_time_s: 500 + seq, observed_at: Date.now() / 1000, player_car_idx: 0, roster_session_num: 2, roster_update: 1, generation: 1,
    gen: 'consistent', ok: true, sample_interval_s: 1.0, counts: { target: cars.length, observed: cars.length, departed: 0, missing: 0, other: 0 }, events: [], cars };
  const why = F.check(s); if (why) throw new Error('synthetic snapshot invalid: ' + why);
  return s;
}
let pass = 0, fail = 0;
const ck = (name, ok, detail) => { if (ok) { pass++; console.log('✅ ' + name); } else { fail++; console.error('❌ ' + name + ' -> ' + JSON.stringify(detail === undefined ? null : detail).slice(0, 700)); } };
const RACE = 'sub:90826494';
const car = (i, rel, more) => Object.assign({ car_idx: i, car_number: String(i), name: 'Driver ' + i, class_pos: i === 3 ? 9 : i, gap_s: rel, rel_gap_s: rel,
  progress_delta: rel === null ? null : rel / 100, on_pit: false, track_surface: 3 }, more || {});
const inPit = (rel = -9, more) => car(3, rel, Object.assign({ on_pit: true, track_surface: 2 }, more || {}));

async function boot() {
  const h = H.boot({ root: __dirname });
  await h.sleep(300);
  h.enterRace({ race: RACE, track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020', carClass: 'GT3' });
  h.w.eval("globalThis.__said=[];const _am=addMsg;addMsg=function(r,t){if(r==='ai')__said.push(String(t));return _am.apply(this,arguments)}");
  h.ev("globalThis.__pre={};const _s=speak;speak=function(x,o){if(o&&/^pit_(entry|rejoin|interim)$/.test(o.kind)){__pre[o.kind]=o.precheck;__pre.prio=o.prio}return _s.apply(this,arguments)}");
  let frame = 100;
  h.pct = 0.5;
  // 自車が laps 周ぶん走る（1/4周ずつ）。周回番号はS/Fラインを越えた時に進む。
  h.drive = async (laps, cars) => {
    for (let i = 0; i < Math.round(laps * 4); i++) {
      if (h.pct + 0.25 >= 1) h.lapNo += 1;
      h.pct = Math.round(((h.pct + 0.25) % 1) * 1000) / 1000;
      await h.frame(h.lapNo, false, cars);
    }
  };
  h.wait = () => h.ev('(()=>{if(!globalThis.__now){globalThis.__now=Date.now;globalThis.__off=0;Date.now=()=>globalThis.__now.call(Date)+globalThis.__off}globalThis.__off+=3100})()');
  h.frame = async (lap, ownPit, cars, extra, epoch) => {
    frame += 1; h.lapNo = lap;
    await h.live(Object.assign({ type: 'telemetry_live', lap, laps_total: 0, session_type: 'Race', on_track: true, on_pit_road: ownPit,
      fuel: 20, position: 10, class_position: 10, competitors: cars, lap_dist_pct: h.pct, source_frame_sequence: frame, session_num: 2, race_instance_id: RACE }, extra || {}),
      { race: RACE, lap, fuel: 20, onPitRoad: ownPit, session: (extra && extra.session_num) || 2, epoch: epoch || 'epoch-a' });
    await h.sleep(20);
  };
  return h;
}
const calls = h => JSON.parse(h.w.eval('JSON.stringify(__said)')).filter(t => /3番|[Cc]ar 3|Auto 3|14番|5番/.test(t));
// 進入前に #3 が 2.1秒前 → 自車ピット → 自車退出（lap 13）。#14 は遠い別の車。
async function ownStop(h) {
  await h.frame(12, false, [car(3, -2.1), car(14, 40)]);
  await h.frame(12, true, [car(3, -2.0), car(14, 40)]);
  await h.frame(13, false, [car(3, 24), car(14, 1.0)]);
}
async function run(name, fn) { const h = await boot(); try { await fn(h); } finally { h.dom.window.close(); } }

(async () => {
  await run('integration', async h => {
    const askPace = async () => {
      const before = JSON.parse(h.w.eval('JSON.stringify(__said)')).length, chats = h.state.chats.length;
      await h.say('なあなあ 後ろの ゼッケン 3番 何秒台？'); await h.sleep(60);
      return { text: JSON.parse(h.w.eval('JSON.stringify(__said)')).slice(before).join(' / '), chats: h.state.chats.length - chats };
    };
    const ask = async name => { await h.bridge(snap([fieldCar(0, 7, 110.1), fieldCar(3, 3, 114.321), fieldCar(4, 44, 102.5)]));
      const r = await askPace(); ck(name, /3番の直近は1分54秒台/.test(r.text) && r.chats === 0, r); };
    await ownStop(h); await h.drive(1, [car(3, 4.2), car(14, 1.0)]);
    await ask('INT-1 途中経過の後、Q-1原文に車番3で答える');
    await h.frame(20, false, [inPit()]);
    await ask('INT-2 相手がピット中もQ-1が答える');
    await h.frame(21, false, [car(3, 2.8)]);
    await ask('INT-3 復帰後もQ-1が答える');
    const all = calls(h).filter(x => !/直近/.test(x));
    ck('INT-4 途中経過・進入・復帰が各1回のまま', all.length === 3 && /まだピットに入っていない/.test(all[0]) && all[1] === '3番がピットに入った。' && all[2] === '3番、コース復帰。後方約3秒。', all);
  });
  console.log(`B320 integration: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
