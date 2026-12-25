#!/usr/bin/env node
'use strict';
// 316 ピット実測の戦略比較：実 renderer.html と実 pit-strategy-compare.js の入口を通す。Bridge(python)・LLM・実音声・実機は含まない。
const H = require('./tests-fullrenderer-harness.js');
const C = require('./desktop/pit-strategy-compare.js');
const { fullPitCalibration } = require('./tests-b316-pit-fixture');
let pass = 0, fail = 0;
const ck = (name, ok, detail) => { if (ok) { pass++; console.log('✅ ' + name); } else { fail++; console.error('❌ ' + name + ' -> ' + JSON.stringify(detail === undefined ? null : detail).slice(0, 600)); } };

(async () => {
  const h = H.boot({ root: __dirname, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok' }, user: { id: 'u1', isMember: true, displayName: 'T' } });
  await h.sleep(300);
  h.set('selMode', 'race'); h.set('sel', 'LunaJP'); h.set('iracingLive', true); h.set('bridgeConnected', true);
  const car = (i, no, rel, more) => Object.assign({ car_idx: i, car_number: no, name: 'Driver ' + no, class_pos: i, gap_s: -rel * -1, rel_gap_s: rel, last_lap_s: 100 }, more || {});
  let frame = 100;
  const tel = async (cal, more = {}) => {
    const snap = h.raceSnap({ race: 'sub:b316', driver: 7, session: 2, lap: more.lap || 5, fuel: 45 - 3 * (more.lap || 5), frame: ++frame });
    await h.bridge(Object.assign({ type: 'telemetry_live', cust_id: 7, lap: 5, laps_total: 20, fuel: 45 - 3 * (more.lap || 5), class_pos: 4, pos: 4, last: 100, driver_pace_median_s: 100, session_type: 'Race', on_track: true, on_pit_road: false,
      track: 'T Full', car_model: 'GT3', car_class: 'GT3', pit_loss_scope: { track: 'T Full', car_model: 'GT3' }, pit_loss_calibration: cal,
      fuel_strategy: { avg_fuel_per_lap: 3 }, competitors: [car(11, '11', -14), car(12, '12', 6.5), car(13, '13', -8.2)],
      race_instance_id: snap.race_instance_id, session_num: snap.session_num, bridge_process_epoch: snap.bridge_process_epoch, canonical_snapshot_id: snap.snapshot_id,
      canonical_snapshot_sequence: snap.snapshot_sequence, source_frame_sequence: snap.source_frame.sequence }, more));
  };
  h.set('strategyStartingFuelL', 60);
  const packet = () => JSON.parse(h.ev('JSON.stringify(pitCompareState.packet)'));
  const valid = () => JSON.parse(h.ev('JSON.stringify(currentPitStrategyCompare())'));
  const sentCmd = cmd => h.state.ws.map(m => { try { return JSON.parse(m); } catch { return {}; } }).filter(m => m.cmd === cmd);

  // 1) 初戦：実測なし → 仮定の秒数で比べない
  await tel(null, { lap: 3 }); await tel(null, { lap: 4 });
  await tel(null);
  let p = packet();
  ck('1 初戦で実測が無い時は比較を成立させず、ピット総損失の未実測と出す（仮定の固定秒・レート・レーン秒を入れない）', p && p.comparable === false && p.blocking[0] === 'pit_total_loss_unmeasured' && !p.inputs.some(r => r.key.startsWith('pit.')) && p.service_only.estimated_stall_s === null && p.service_only.last_measured_stop === null, p);
  ck('1b 初戦で渡すのは観測燃費からの追加給油量まで。停止時間・総損失・案は無い', p.service_only.add_l > 0 && p.cases.length === 0 && p.recommendation === null && valid().valid === true, p.service_only);
  ck('2 監視対象は前後10秒以内で一番近い同クラス車（車番・Driver名つき）', p.watch && p.watch.car_number === '12' && p.watch.driver_name === 'Driver 12' && p.watch.source === 'nearest_within_10s', p.watch);

  // 3) 給油のみ1回：停止時間まで
  const one = { pit_model: { stage: 'service_only', revision: 'rev-one', fuel_only_sample_count: 1, excluded_reasons: {}, normal_sample_count: 0, fuel_service: { available: false },
    lane_transit_s: null, last_fuel_only: { sample_id: 's1', fuel_added_l: 25, stall_s: 19.4 }, samples: [], prediction_error: null, compare_outcomes: [] } };
  await tel(one, { lap: 6 });
  p = packet();
  ck('3 給油のみの実測1件：追加給油量と前回の停止時間だけ。総損失・合流順位・案の比較は出さない', p.comparable === false && p.service_only.available && p.service_only.add_l > 0 && p.service_only.estimated_stall_s === null && p.service_only.last_measured_stop.stall_s === 19.4 && p.cases.length === 0 && valid().valid === true, p.service_only);
  const block = C.promptBlock(p);
  ck('3b LUNAへは未実測の注意と前回値を渡し、返答照合の数値にも含まれる', /pit_total_loss_unmeasured/.test(block) && /stageがfullでない間/.test(block) && C.numberSets(p).sec.has('19.4'), block.slice(0, 300));

  // 4) 実測が改訂されたら古い計算は使わない
  h.ev("lastTelemetry.pit_loss_calibration={pit_model:{stage:'service_only',revision:'rev-two'}}");
  ck('4 実測の版が変わった後は、前の計算パケットを拒否する（stale_pit_measurement）', valid().valid === false && valid().reasons.includes('stale_pit_measurement'), valid());

  await tel({ pit_model: Object.assign({}, one.pit_model, { revision: 'rev-two' }) }, { lap: 6 });
  ck('4b 同じLapの途中で版が変わったら再計算し、新しい版の計算を使う', packet().pit_measurement.revision === 'rev-two' && valid().valid === true, valid());

  // 5) 総損失が揃う → 比較が成立し、監視対象を含む
  await tel(fullPitCalibration(), { lap: 7 });
  p = packet();
  ck('5 実測が揃えば比較が成立し、入力の出所は実測（pit.*がobserved）', p.comparable === true && p.inputs.filter(r => r.key.startsWith('pit.')).every(r => r.source === 'observed') && p.pit_measurement.stage === 'full', { b: p.blocking, i: p.inputs.filter(r => r.key.startsWith('pit.')) });

  // 6) 監視対象：進入後は選び直さず、進入前の秒差を保持（自車ピットレーンの観測は画面側の関数へ直接渡す。harnessのcanonical固定値は on_pit_road=false）
  const w = JSON.parse(h.ev("JSON.stringify(pitWatchView({...lastTelemetry,lap:8,on_pit_road:true,competitors:[{car_idx:12,car_number:'12',rel_gap_s:25},{car_idx:13,car_number:'13',rel_gap_s:-1}]}))"));
  ck('6 自車がピットレーンに入った後は対象を変えず、進入前の秒差を残す', w.car_number === '12' && w.rel_gap_s === 6.5 && w.gap_lap === 7, w);

  // 7) Driverの指定
  await tel(fullPitCalibration(), { lap: 9 });
  await h.say('13番を監視して');
  const w2 = JSON.parse(h.ev('JSON.stringify(pitWatchState.target)'));
  ck('7 「13番を監視して」で対象が変わる（LLMを呼ばない）', w2.car_idx === 13 && w2.source === 'driver_declared' && h.state.chats.length === 0, { w2, chats: h.state.chats.length });

  // 8) 訂正
  await h.say('さっきのピットはタイヤも替えた');
  const inv = sentCmd('pit_sample_invalidate');
  ck('8 訂正は同じコース・車のキーでBridgeへ送る（LLMを呼ばない）', inv.length === 1 && inv[0].track === 'T Full' && inv[0].car_model === 'GT3' && h.state.chats.length === 0, inv);
  await h.bridge({ type: 'pit_sample_invalidated', ok: true, sample_id: 's1' });
  ck('8b Bridgeの結果を受けて、外したことを返す', h.ev("messages.slice(-1)[0].content") === '直近のピット記録を比較から外した。', h.ev("messages.slice(-1)[0].content"));

  // 9) 予測と実結果
  h.ev("pitWatchState.target={car_idx:12,car_number:'12',source:'nearest_within_10s',trusted:null,pit_state:'pitted'}");
  h.ev("pitOutcomeState.pending={scope:pitCompareScopeKey(lastTelemetry),cust_id:7,car_idx:12,calc_id:'abcd1234',rival_no:'12',option_id:'now',pit_lap:9,predicted:'own',own_pitted:false,own_exit_lap:null}");
  const seen = (lap, ownPit) => h.ev(`observeCompareOutcome({...lastTelemetry,lap:${lap},on_pit_road:${ownPit},competitors:[{car_idx:12,car_number:'12',rel_gap_s:-2.5}]})`);
  seen(9, true); seen(10, false);
  const early = sentCmd('pit_compare_outcome').length;
  seen(11, false); seen(12, false);
  const out = sentCmd('pit_compare_outcome');
  ck('9 両車のピット後、合流して1周たってから予測と実際の前後を一度だけ保存する', early === 0 && out.length === 1 && out[0].outcome.predicted === 'own' && out[0].outcome.actual === 'rival' && out[0].outcome.calc_id === 'abcd1234', { early, out });

  // Replay the Bridge-provided calibration through the actual renderer input builder.
  const stored = out[0].outcome;
  const replayHistory = (raceId, results) => JSON.parse(h.ev(`JSON.stringify(pitCompareInputFromLive({
    ...lastTelemetry, race_instance_id: ${JSON.stringify(raceId)},
    pit_loss_calibration: { ...lastTelemetry.pit_loss_calibration,
      pit_model: { ...lastTelemetry.pit_loss_calibration.pit_model, compare_outcomes: ${JSON.stringify(results)} } }
  }).pit_measurement.compare_outcomes)`));
  ck('322.5 同じレースの答え合わせを過去の実績と扱わない', replayHistory(stored.race_instance_id, [stored]).length === 0);
  const recalled = replayHistory('sub:next', [stored, {...stored, invalidated:true}, {...stored, race_instance_id:null}, {...stored, cust_id:8}, {...stored, cust_id:null}]);
  ck('322.5 別レースでは同条件の計測だけを引き継ぎ、訂正済みと所属不明を外す',
    recalled.length === 1 && recalled[0].actual === 'rival' && !Object.hasOwn(recalled[0], 'rival_no'), recalled);
  const prompt = C.promptBlock({pit_measurement:{compare_outcomes:recalled}});
  ck('322.5 戦略比較が以前の予測と実測の違いを参照する', prompt.includes('"past_results":[["own","rival"]]'), prompt);

  ck('E rendererの例外なし', h.state.errors.length === 0, h.state.errors);
  console.log(`\nB316 pit e2e: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('FATAL', e); process.exit(1); });
