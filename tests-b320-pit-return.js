#!/usr/bin/env node
'use strict';
// 320 P-2（共有MD 38246 Owner確定）：監視車の実ピット進入で1回、コースへの合流確認で1回。最大2回。
//   出所：12/18 Monza（OMORAY-bridge-debug-20261218-1452.log）15:38:05、比較予測が無く #3 の監視が解除され何も伝えなかった。
//   実 renderer.html の受信入口（telemetry_live）を通す。数値は推定。Bridge(python)・実音声・実機は含まない。
const H = require('./tests-fullrenderer-harness.js');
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
  await run('main', async h => {
    await ownStop(h);
    await h.drive(0.75, [car(3, 4.2), car(14, 1.0)]);
    ck('P2-1 退出直後・1周走る前は何も言わない（周回番号が進んでいても）', calls(h).length === 0 && h.lapNo === 14, { l: h.lapNo, c: calls(h) });
    await h.drive(0.25, [car(3, 4.2), car(14, 1.0)]);
    ck('P2-19 自車退出から1周走っても未入庫なら、途中経過を1回', calls(h).length === 1 && calls(h)[0] === '3番はまだピットに入っていない。現在は後方約4秒。', calls(h));
    await h.drive(1.5, [car(3, 4)]); await h.frame(19, false, [car(3, 25)]);
    ck('P2-20 途中経過は1回だけ', calls(h).length === 1, calls(h));
    await h.frame(20, false, [inPit()]);
    ck('P2-2 自車退出の7周後でも、実進入で1回（失効しない・予測不要）', calls(h).length === 2 && calls(h)[1] === '3番がピットに入った。', calls(h));
    await h.frame(20, false, [inPit(-9, { track_surface: 1 })]); await h.frame(21, false, [inPit()]);
    await h.bridge({ type: 'connected', schema_version: 1, bridge_process_epoch: 'epoch-a' });
    await h.frame(21, false, [inPit(-7)]);
    ck('P2-3 同じピット中の反復・再接続で増えない（再接続後の受信が処理された上で）', h.ev('lastTelemetry.competitors[0].rel_gap_s') === -7 && calls(h).length === 2, calls(h));
    for (const more of [{ track_surface: 2 }, { track_surface: -1 }, { track_surface: null }, { on_pit: null }]) await h.frame(21, false, [car(3, 0.9, more)]);
    h.wait(); await h.frame(21, false, [car(3, 0.9, { track_surface: 2 })]);
    ck('P2-4 合流未確認（ピットレーン不明・コース上でない・track_surface欠測/ガレージ）は言わない', calls(h).length === 2, calls(h));
    await h.frame(21, false, [car(3, 2.8)]);
    ck('P2-5 合流を確認して新鮮な値があれば、その場で後方約3秒', calls(h).length === 3 && calls(h)[2] === '3番、コース復帰。後方約3秒。', calls(h));
    ck('P2-21 通知は安全コール（P0/P1）より低い優先度・並走と言わない', h.ev('__pre.prio===SPEAK_PRIO.P2_PROCEDURE') && !calls(h).some(x => /並走/.test(x)));
    await h.frame(22, false, [car(3, 3)]); await h.frame(23, false, [inPit()]); await h.frame(24, false, [car(3, 5)]);
    ck('P2-6 進入・復帰は各1回（1周後の追報も無い）', calls(h).length === 3, calls(h));
  });
  for (const [name, exitPct] of [['before-line', 0.97], ['after-line', 0.03]]) {
    await run(name, async h => {
      await h.frame(12, false, [car(3, -2.1)]); await h.frame(12, true, [car(3, -2)]);
      h.pct = exitPct; await h.frame(12, false, [car(3, 6)]);
      h.pct = (exitPct + 0.05) % 1; await h.frame(13, false, [car(3, 6)]);
      const early = calls(h).length;
      await h.drive(0.75, [car(3, 6)]);
      const mid = calls(h).length;
      await h.drive(0.25, [car(3, 6)]);
      ck(`P2-31 出口がS/Fの${exitPct > 0.5 ? '手前' : '先'}：周回番号でなく1周走ってから`, early === 0 && mid === 0 && calls(h).length === 1 && /まだピットに入っていない/.test(calls(h)[0]), { early, mid, c: calls(h) });
    });
  }
  await run('nopct', async h => {
    await ownStop(h); h.pct = null;
    for (const lap of [14, 15, 16]) await h.frame(lap, false, [car(3, 6)]);
    ck('P2-32 走行位置が無ければ途中経過は言わない', calls(h).length === 0, calls(h));
  });
  await run('ahead', async h => {
    await ownStop(h); await h.frame(15, false, [inPit()]); await h.frame(16, false, [car(3, -1.9)]);
    ck('P2-22 前方', calls(h)[1] === '3番、コース復帰。前方約2秒。', calls(h));
  });
  await run('wait', async h => {
    await ownStop(h); await h.frame(15, false, [inPit()]);
    await h.frame(16, false, [car(3, null, { gap_s: 30 })]);
    ck('P2-23 値がまだ無い間（3秒以内）は待つ', calls(h).length === 1, calls(h));
    await h.frame(16, false, [car(3, 6)]);
    ck('P2-24 3秒以内に取れたら、位置付きで1回だけ', calls(h).length === 2 && calls(h)[1] === '3番、コース復帰。後方約6秒。', calls(h));
  });
  await run('nogap', async h => {
    await ownStop(h); await h.frame(15, false, [inPit()]);
    await h.frame(16, false, [car(3, null, { gap_s: 30 })]); h.wait();
    await h.frame(16, false, [car(3, null, { gap_s: 30 })]);
    await h.frame(16, false, [car(3, 6)]); await h.frame(17, false, [car(3, 6)]);
    ck('P2-7 3秒過ぎても値が無ければ復帰だけを1回。後から秒差を追わない', calls(h).length === 2 && calls(h)[1] === '3番、コース復帰。', calls(h));
  });
  await run('side', async h => {
    await ownStop(h); await h.frame(15, false, [inPit()]);
    await h.frame(16, false, [car(3, 0.1)]); h.wait(); await h.frame(16, false, [car(3, -0.2)]);
    ck('P2-25 並走と区別できない近さは、前後・並走を言わず復帰だけ', calls(h).length === 2 && calls(h)[1] === '3番、コース復帰。', calls(h));
  });
  await run('lapped', async h => {
    await ownStop(h); await h.frame(15, false, [inPit()]); await h.frame(16, false, [car(3, 4, { progress_delta: 1.04 })]);
    ck('P2-8 周回差は周で言う', calls(h)[1] === '3番、コース復帰。後方約1周。', calls(h));
  });
  await run('ambiguous', async h => {
    await ownStop(h);
    await h.drive(0.75, [car(3, 4)]); await h.drive(1, [car(3, null, { gap_s: 4 })]); await h.drive(1.5, [car(3, 4)]);
    ck('P2-26 途中経過は根拠が無い周には言わず、後の周にも回さない', calls(h).length === 0, calls(h));
    await h.frame(15, false, [inPit()]); await h.frame(16, false, [car(3, 4, { progress_delta: 0.7 })]); h.wait(); await h.frame(16, false, [car(3, 4, { progress_delta: 0.7 })]);
    ck('P2-9 前後が決められない時は復帰だけ', calls(h).length === 2 && calls(h)[1] === '3番、コース復帰。', calls(h));
  });
  await run('before', async h => {
    await h.frame(12, false, [car(3, -2.1)]);
    await h.frame(12, false, [inPit()]);
    await h.frame(12, true, [inPit()]);                                  // 自車も後からピット
    ck('P2-10 相手が先に入った場合も実進入で1回', calls(h).length === 1 && /ピットに入った/.test(calls(h)[0]), calls(h));
    await h.frame(12, true, [car(3, 30)]);
    ck('P2-11 自車がピット内の間の相手の合流は、車間を添えずに1回', calls(h).length === 2 && calls(h)[1] === '3番、コース復帰。', calls(h));
    await h.frame(13, false, [car(3, 20), car(14, 1)]); await h.frame(14, false, [car(3, 20), car(14, 1)]);
    ck('P2-12 相手が先にピットを終えていたら「まだ入っていない」と言わない', calls(h).length === 2, calls(h));
  });
  await run('second-stop', async h => {
    await h.frame(12, false, [car(3, -2.1)]); await h.frame(12, false, [inPit()]); await h.frame(12, false, [car(3, -2)]);
    await h.frame(12, true, [car(3, -2)]); await h.frame(13, false, [car(3, 20)]); await h.frame(14, false, [car(3, 20)]);
    ck('P2-27 前の停止を通知した同じ車でも「まだ入っていない」と言わない', calls(h).length === 2, calls(h));
  });
  await run('during', async h => {
    await h.frame(12, false, [car(3, -2.1)]); await h.frame(12, true, [car(3, -2)]); await h.frame(12, true, [inPit()]);
    ck('P2-13 自車ピット中の相手の進入も1回', calls(h).length === 1, calls(h));
  });
  await run('direct', async h => {
    // 自車10位。#3（9位）は8秒前、#14（14位）は1秒後ろ → 順位を争う #3 を追う
    await h.frame(12, false, [car(14, 1.0), car(3, -8)]);
    await h.frame(12, false, [inPit(), car(14, 1.0)]);
    ck('P2-28 一番近い車より、順位を直接争う車を優先', calls(h).length === 1 && /^3番/.test(calls(h)[0]), calls(h));
  });
  await run('direct-switch', async h => {
    await h.frame(12, false, [car(14, 1.0), car(3, -30)]);
    await h.frame(12, false, [car(14, 1.0), car(3, -5)]);
    await h.frame(12, false, [car(14, 1.0, { on_pit: true, track_surface: 2 }), inPit()]);
    ck('P2-29 直接争う車が10秒以内に来たら監視を替える', calls(h).length === 1 && /^3番/.test(calls(h)[0]), calls(h));
  });
  await run('driver', async h => {
    await h.frame(12, false, [car(3, -2), car(5, -20)]);
    h.ev("noteDriverWatchTarget('5番を監視して')");
    await h.frame(12, false, [car(3, -2), car(5, -20)]);
    await h.frame(12, false, [car(3, -2), car(5, -20, { on_pit: true, track_surface: 2 })]);
    ck('P2-30 Driver指定の車を最優先', calls(h).filter(x => /ピットに入った/.test(x)).join() === '5番がピットに入った。', calls(h));
  });
  await run('identity', async h => {
    await ownStop(h);
    await h.frame(14, false, [inPit(-9, { car_number: '33' })]);
    await h.frame(14, false, [inPit(-9, { car_number: null })]);
    await h.frame(14, false, [car(14, 1, { on_pit: true, track_surface: 2 })]);
    ck('P2-14 車番違い・車番欠測・別の車の進入は言わない', calls(h).length === 0, calls(h));
  });
  await run('session', async h => {
    await ownStop(h);
    await h.frame(14, false, [inPit()], { session_num: 3 });
    await h.frame(15, false, [car(3, 4)], { session_num: 3 });
    ck('P2-15 セッションが変われば持ち越さない', calls(h).length === 0, calls(h));
  });
  await run('practice', async h => {
    await h.frame(12, false, [car(3, -2)], { session_type: 'Practice' });
    await h.frame(12, false, [inPit()], { session_type: 'Practice' });
    ck('P2-16 練習では言わない', calls(h).length === 0, calls(h));
  });
  await run('stale', async h => {
    await ownStop(h); await h.frame(15, false, [inPit()]);
    const entryNow = h.ev('__pre.pit_entry()');
    await h.frame(16, false, [car(3, 3.8)]);
    ck('P2-17 進入コールは、再生前に相手が出ていたら捨てる', entryNow === true && h.ev('__pre.pit_entry()') === false);
    const fresh = h.ev('__pre.pit_rejoin()');
    const old = h.ev('(()=>{const n=Date.now;Date.now=()=>n()+3500;const r=__pre.pit_rejoin();Date.now=n;return r})()');
    await h.frame(16, false, [car(3, -0.9)]);
    ck('P2-18 復帰コールは、古い受信・前後が変わった時は捨てる', fresh === true && old === false && h.ev('__pre.pit_rejoin()') === false, { fresh, old });
  });
  console.log(`B320 pit return: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
