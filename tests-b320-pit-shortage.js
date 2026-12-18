#!/usr/bin/env node
'use strict';
// 320 P-3：ピット案を比べられない時、実測の内訳・不足の理由・次に要るサンプルを言う（共有MD 38346）。
//   出所：12/18 Monza 15:34:46「この週 ピット 入ったら出るときはどう？」→定型「今の情報ではピット案を比べられない」。給油のみの実測は34.81Lの1件。
//   実測の要約は実 PitLossCalibrator（保存→読み直し）で作り、実 renderer.html の受信と会話の入口を通す。Bridgeのループ・実LLM・実音声は含まない。
const { execFileSync } = require('child_process');
const H = require('./tests-fullrenderer-harness.js');
const F = require('./desktop/field-snapshot.js');
const U = require('./desktop/undercut-forecast.js');
let pass = 0, fail = 0;
const ck = (name, ok, detail) => { if (ok) { pass++; console.log('✅ ' + name); } else { fail++; console.error('❌ ' + name + ' -> ' + JSON.stringify(detail === undefined ? null : detail).slice(0, 700)); } };
const CAL = JSON.parse(execFileSync('python3', [__dirname + '/tests-b320-pit-shortage.py'], { encoding: 'utf8' }));
const RACE = 'sub:90826494';
const Q = 'この週 ピット 入ったら出るときはどう？';

async function boot() {
  const h = H.boot({ root: __dirname, chat: () => ({ text: 'LLM-REPLY。' }) });
  await h.sleep(300);
  h.enterRace({ race: RACE, track: 'T Full', car: 'GT3', carClass: 'GT3' });
  h.w.eval("globalThis.__said=[];const _am=addMsg;addMsg=function(r,t){if(r==='ai')__said.push(String(t));return _am.apply(this,arguments)}");
  h.set('strategyStartingFuelL', 60);
  let seq = 0;
  h.feed = async (cal, lapsTotal = 26, flag = 'green') => {
    seq += 1;
    const cars = [0, 3, 14].map((i, k) => ({ i, no: String(i || 7), c: 1, r: 'car', p: k + 1, cp: k + 1, l: 11, lc: 10, d: 0.4 - k * 0.02, f2: 0, est: 0, ll: 108.2, pit: 0, s: 3, st: 'ok' }));
    const s = { type: 'field_snapshot', schema_version: 1, seq, race_instance_id: RACE, session_num: 2, bridge_process_epoch: 'epoch-a', source_frame_sequence: seq, session_time_s: 1000 + seq,
      observed_at: Date.now() / 1000, player_car_idx: 0, roster_session_num: 2, roster_update: 1, generation: 1, gen: 'consistent', ok: true, sample_interval_s: 1.0,
      counts: { target: 3, observed: 3, departed: 0, missing: 0, other: 0 }, events: [], cars };
    const why = F.check(s); if (why) throw new Error(why);
    await h.bridge(s);
    await h.live({ type: 'telemetry_live', lap: 11, laps_total: lapsTotal, fuel: 20, class_pos: 1, pos: 1, last: 108, driver_pace_median_s: 108, session_type: 'Race', on_track: true, on_pit_road: false,
      track: 'T Full', car_model: 'GT3', car_class: 'GT3', pit_loss_scope: { track: 'T Full', car_model: 'GT3' }, pit_loss_calibration: cal, pit_loss_caution_state: flag,
      fuel_strategy: { avg_fuel_per_lap: 3 }, competitors: [] }, { race: RACE, driver: 7, session: 2, lap: 11, fuel: 20, frame: 100 + seq });
    await h.sleep(30);
  };
  // 実際に読み上げへ渡した確定返答（診断ログ PIT_CALCULATED_REPLY）を読む。
  h.ask = async () => {
    const lines = () => h.diag(/PIT_CALCULATED_REPLY/);
    const before = lines().length;
    await h.say(Q); await h.sleep(150);
    return lines().slice(before).map(t => JSON.parse(t.slice(t.indexOf('{'))).text).join(' / ');
  };
  return h;
}
async function reply(cal, lapsTotal, flag) {
  const h = await boot();
  try {
    await h.feed(cal, lapsTotal, flag); await h.feed(cal, lapsTotal, flag);
    const text = await h.ask();
    return { text, packet: JSON.parse(h.ev('JSON.stringify(pitCompareState.packet&&{m:pitCompareState.packet.pit_measurement,b:pitCompareState.packet.undercut_forecast&&pitCompareState.packet.undercut_forecast.blocking,c:pitCompareState.packet.undercut_forecast&&pitCompareState.packet.undercut_forecast.comparable})')) };
  } finally { h.dom.window.close(); }
}

(async () => {
  let r = await reply(CAL.one.same);
  ck('P3-1 給油のみ1件（Monza）：件数と量、違う量であと1回、合流予測は別条件', /給油だけの実測は1件、35リットル。違う量の給油だけの停止があと1回/.test(r.text) && /合流位置の予測は別の条件で、有効な実測は3件中1件/.test(r.text) && !/LLM-REPLY/.test(r.text), r);
  r = await reply(CAL.same_amount.same);
  ck('P3-2 同じ量が2件：量の違いが要ると言い、「あと1回」と言わない', /2件あるが、量がほぼ同じ/.test(r.text) && !/あと1回/.test(r.text), r);
  r = await reply(CAL.tyre_mixed.same);
  ck('P3-3 タイヤ混入：使えない停止があることを言う（有効は1件）', /実測は1件/.test(r.text) && /タイヤ作業があった、または未確認の停止は使えない/.test(r.text) && /3件中2件/.test(r.text), r);
  r = await reply(CAL.tyre_only.same);
  ck('P3-4 有効0件：2回要る（「あと1回」と言わない）', /給油だけの実測がまだ無い/.test(r.text) && /2回要る/.test(r.text) && !/あと1回/.test(r.text), r);
  r = await reply(CAL.none.other_track);
  ck('P3-5 別のコースの実測は使わない（要約が無いので断定せず確認できないと言う）', CAL.none.other_track === null && /確認できていない/.test(r.text) && !/35リットル/.test(r.text), r);
  r = await reply(CAL.full.same);
  ck('P3-6 係数が成立：不足の説明を出さない', r.packet && r.packet.m.fuel_service.available === true && !/給油だけの(実測|停止)/.test(r.text) && !/ピット案はまだ比べられない/.test(r.text), r);
  r = await reply(CAL.one.same, 0);
  ck('P3-7 総周回も欠けていても、主な不足（給油の実測）を言う。総周回を理由にしない', /給油だけの実測は1件/.test(r.text) && !/周回/.test(r.text), r);
  const only = U.consultationReply({ blocking: ['missing_input:total_laps'] }, true, { fuel_service: CAL.full.same.pit_model.fuel_service });
  ck('P3-8 終了間際の総周回だけの欠測：従来の返答のまま（実測不足と言わない）', /今の情報ではピット案を比べられない/.test(only) && !/給油/.test(only), only);
  const inPit = U.consultationReply({ blocking: ['own_in_pit'] }, true, CAL.one.same.pit_model);
  ck('P3-9 ピットレーン走行中の返答は従来のまま', /ピットレーン走行中/.test(inPit) && !/給油だけ/.test(inPit), inPit);
  const en = U.consultationReply({ blocking: ['missing_input:pit.{transit_extra_s,fixed_stall_s,fuel_rate_s_per_l}'] }, false, CAL.one.same.pit_model);
  ck('P3-10 英語でも同じ内容', /One fuel-only stop measured, 35 litres\. One more/.test(en), en);
  r = await reply(CAL.one.caution, 26, 'caution');
  ck('P3-11 コーション中・グリーンに1件だけ：コーション中の実測が無いと言う（無条件の「まだ無い」「2回要る」と言わない）', CAL.one.caution === null && /コーション中の給油だけの実測はまだ無い。グリーンフラッグ中の実測は/.test(r.text) && !/このコースと車の|2回要る|あと1回/.test(r.text), r);
  r = await reply(CAL.yellow_normals.caution, 26, 'caution');
  ck('P3-12 コーションの記録はあるが給油が無い：同じくコーション中と言う', !!CAL.yellow_normals.caution && /コーション中の給油だけの実測はまだ無い。グリーンフラッグ中の実測は/.test(r.text) && !/2回要る/.test(r.text), r);
  r = await reply(null, 26, 'green');
  ck('P3-13 要約が届いていない：「無い」と断定しない', /確認できていない/.test(r.text) && !/まだ無い|2回要る/.test(r.text), r);
  r = await reply(CAL.tyre_only.same, 26, null);
  ck('P3-14 旗の条件が分からない：「無い」と断定しない', /確認できていない/.test(r.text) && !/まだ無い|2回要る/.test(r.text), r);
  r = await reply(CAL.one.same, 26, 'caution');
  ck('P3-15 コーション中で実測がある時の前置き', /コーション中の条件では、給油だけの実測は1件/.test(r.text) && !/黄旗|緑旗/.test(r.text), r);
  r = await reply(CAL.one.same, 26, 'green');
  ck('P3-16 グリーン中の返答に旗の話を入れない', !/コーション|グリーン|黄旗|緑旗/.test(r.text), r);
  const enY = U.consultationReply({ blocking: ['missing_input:pit.{x}'] }, false, { received: true, caution_state: 'caution', fuel_only_sample_count: 0 });
  ck('P3-17 英語は under caution / green flag', /under caution/.test(enY) && /Green flag/.test(enY) && !/yellow/i.test(enY), enY);
  console.log(`B320 pit shortage: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
