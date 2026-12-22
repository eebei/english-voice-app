#!/usr/bin/env node
'use strict';
// 322 ② アンダーカットの記録（取得値→比較→推奨→実績）。単体＋実renderer（富士の合成入力・実入口）。
const H = require('./tests-fullrenderer-harness.js');
const Fuji = require('./fixtures/u2/fuji-gt-sprint-synthetic.js');
const U = require('./desktop/undercut-forecast.js');
const L = require('./desktop/undercut-ledger.js');
const ROOT = __dirname;
let pass = 0, fail = 0;
const ck = (n, ok, d) => { (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 600))); ok ? pass++ : fail++; };
const cases = Fuji.build(), FC = Fuji.CONST;
const secW = U.compute(cases.wait_loses.input), prW = U.proposal(secW, null);
const rec = L.makeRecord(secW, prW, 1);
// 単体
ck('L1 記録に推奨・周・給油量・入力の出所・比べた案が入る', rec && rec.option_id === 'now' && rec.pit_lap === 9 && rec.add_l > 0 && rec.inputs.transit_s.source === 'assumed' && rec.options.length === 3 && rec.rival.no === '11', rec);
const t = L.basisReply(rec, null, 'ja', {});
ck('L2 根拠の返答：使った値と出所(仮定)・比べた案・相手の先入れは仮定と言う。作った数字を含まない', /残燃料39\.2L/.test(t) && /（仮定）/.test(t) && /#11の動き（先に入る想定は仮定）/.test(t) && /今入る＝約2\.7秒前/.test(t) && /次の周に入る＝約3秒後ろ/.test(t), t);
const secE = U.compute(cases.early_loses.input), recE = L.makeRecord(secE, U.proposal(secE, null), 2);
const t2 = L.basisReply(rec, recE, 'ja', {});
ck('L3 推奨が変わった時は代案を先に言う（いまは…案に変わっている）', recE.option_id !== rec.option_id ? /変わっている/.test(t2) : true, [rec.option_id, recE.option_id, t2]);
ck('L4 変化理由：相手が先に入った／相手の想定が変わった／変化なし=null', L.changeReason(rec, { ...rec }) === null && L.changeReason(rec, { ...rec, option_id: 'next', pit_lap: 10, rival: { no: '11', car_idx: 1, stops_done: 1 } }) === 'rival_stopped');
const rc = L.reconcile(rec, { pit_lap: 9, add_l: 10, rival_side: 'ahead', rival_stopped: true }, 'ja');
ck('L5 答え合わせ：想定どおり(自車が前)なら as_predicted、周と給油量を並べる', rc.verdict === 'as_predicted' && /自車が前/.test(rc.text) && /予定10\.2L.*実際10L|予定10\.2Lに対して実際10L/.test(rc.text) && /予定の9周目どおり/.test(rc.text), rc);
ck('L6 想定と逆なら worse、前後が取れない時は前後に触れない', L.reconcile(rec, { pit_lap: 9, rival_side: 'behind', rival_stopped: true }, 'ja').verdict === 'worse' && !/自車が前|自車が後ろ/.test(L.reconcile(rec, { pit_lap: 10, add_l: 9 }, 'ja').text));
ck('L7 質問判定：根拠・他案は拾い、ラップタイム・ピットロス値の質問は拾わない', ['根拠は？', 'なんでその判断？', '他の案は？', '待つとどうなる？'].every(x => L.isBasisQuestion(x)) && !['今のラップタイムは？', 'ピットロスはいくら？', '後ろは誰？'].some(x => L.isBasisQuestion(x)));
ck('L9 別の質問を奪わない：「なんで遅いの？」「Why am I slow in sector two?」は根拠質問にしない。ピット文脈つきと「根拠は？」は拾う', !L.isBasisQuestion('なんで遅いの？') && !L.isBasisQuestion('Why am I slow in sector two?') && L.isBasisQuestion('なんでピットに入るの？') && L.isBasisQuestion('根拠は？') && L.isBasisQuestion('Why pit now?') && !['燃費セーブで走るコツは？', '節約すればタイヤももつ？', 'ピットリミッターはなんで必要？', 'さっきのピット作業はなんで遅かったの？'].some(x => L.isBasisQuestion(x)) && L.isBasisQuestion('燃費セーブ案は？'));
ck('L10 相手がまだ入っていない時は前後を判定しない(worse と言わない)', (() => { const r = L.reconcile(rec, { pit_lap: 9, add_l: 10, rival_side: 'behind', rival_stopped: false }, 'ja'); return r.verdict === 'not_comparable' && !/自車が(前|後ろ)/.test(r.text); })());
const fs = L.fuelSaveNeed(secW);
ck('L8 燃費セーブの目安：値が取れる時だけ返す（available と1周あたり節約量）', fs && typeof fs.available === 'boolean' && fs.save_per_lap_l >= 0, fs);

// 実renderer
(async () => {
  const h = H.boot({ root: ROOT, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok-u1' }, user: { id: 'u1', isMember: true, displayName: 'T' } });
  await h.sleep(300);
  h.set('selMode', 'race'); h.set('sel', 'LunaJP'); h.set('iracingLive', true); h.set('bridgeConnected', true);
  const input = cases.wait_loses.input, snap = input.snapshot, RID = snap.race_instance_id, realNow = Date.now.bind(Date);
  const feedTel = async (lap, fuel, remaining, extra) => { const sn = h.raceSnap({ race: RID, epoch: snap.bridge_process_epoch, driver: 7, session: 2, lap, fuel }); await h.bridge(Object.assign({ type: 'telemetry_live', pit_loss_calibration: require('./tests-b316-pit-fixture').fullPitCalibration(), lap, fuel, pos: 3, class_pos: 3, last: FC.L, best: FC.L, driver_pace_median_s: FC.L, session_time_remaining_s: remaining, gap_ahead: 20, gap_behind: 3, competitors: [],
    cust_id: 7, session_type: 'Race', session_num: 2, track: 'Fuji Speedway', car_model: 'GT3', car_class: 'GT3', on_track: true, on_pit_road: false, race_instance_id: sn.race_instance_id, bridge_process_epoch: sn.bridge_process_epoch,
    canonical_snapshot_id: sn.snapshot_id, canonical_snapshot_sequence: sn.snapshot_sequence, source_frame_sequence: sn.source_frame.sequence }, extra || {})); };
  await feedTel(0, FC.startFuel, null);
  for (let lap = 6; lap <= 8; lap++) await feedTel(lap, FC.startFuel - FC.burn * (lap - 1), (FC.totalLaps - lap) * FC.L - 40);
  await h.bridge({ ...snap, observed_at: realNow() / 1000 });
  const fuel9 = FC.startFuel - FC.burn * (FC.ownLap + FC.ownD - 1);
  await feedTel(9, fuel9, 1500);
  await h.bridge({ ...snap, observed_at: realNow() / 1000 });
  await feedTel(10, fuel9 - FC.burn, 1400);
  const lapNow = 10, fuelNow = fuel9 - FC.burn;
  // 実入口の計算が「今入る」の判断期限に達する場面は合成入力では作りにくいので、富士の判断(今入る)の計算結果を、実の maybeProposeUndercut に渡す（提案→記録の配線を通す）。
  h.w.__secW = JSON.parse(JSON.stringify(secW));
  h.ev("(()=>{const s=window.__secW;s.observed_at=Object.assign({},s.observed_at,{bridge_process_epoch:lastTelemetry.bridge_process_epoch});undercutState.proposalLapKey='';maybeProposeUndercut({calc_id:s.calc_id,undercut_forecast:s},'lap');})()");
  const ledger = () => JSON.parse(h.ev('JSON.stringify(undercutLedger.records)'));
  const spoken = () => h.diag(/LunaJP\]/).map(x => x.replace(/^\[LunaJP\]\s*/, ''));
  let recs = ledger();
  ck('R1 実入口：提案を出した時に記録が1件残り、提案文と同じ推奨(今入る)・相手#11', recs.length === 1 && recs[0].option_id === 'now' && recs[0].rival && recs[0].rival.no === '11' && recs[0].status === 'proposed', recs);
  const n0 = h.state.chats.length;
  await h.say('その判断の根拠は？');
  const last = spoken().slice(-1)[0] || '';
  ck('R2 根拠の追質問：LLMへ送らず(chatsが増えない)、記録した値(残燃料・通過/作業秒・仮定・比較した案)で答える', h.state.chats.length === n0 && /残燃料/.test(last) && /通過12秒/.test(last) && /＝約/.test(last), { chats: h.state.chats.length - n0, last });
  await h.say('他の案だとどうなる？');
  const last2 = spoken().slice(-1)[0] || '';
  ck('R3 他案の追質問も、同じ記録から比較を答える', /次の周に入る＝|限界まで待つ＝/.test(last2), last2);
  // ピット：入庫(3標本以上) → 給油 → 出庫
  // 入庫(3標本以上)→給油→出庫は、実のピット完了観測(observeOwnPitCompletion)へ直接流す（同一周のtelemetryは重複として捨てられるため）。
  h.ev("(()=>{for(let i=0;i<4;i++) observeOwnPitCompletion({...lastTelemetry,on_pit_road:true});observeOwnPitCompletion({...lastTelemetry,on_pit_road:false,fuel:Number(lastTelemetry.fuel)+10});})()");
  recs = ledger();
  ck('R4 ピット完了で記録が実績待ちになり、入った周と給油量(約10L)が入る', recs[0].status === 'awaiting_actual' && recs[0].actual && recs[0].actual.pit_lap === lapNow && Math.abs(recs[0].actual.add_l - 10) < 0.2, recs[0]);
  await feedTel(lapNow + 1, fuelNow + 10 - FC.burn, 1250);
  await feedTel(lapNow + 2, fuelNow + 10 - FC.burn * 2, 1150);
  await h.bridge({ ...snap, seq: snap.seq + 50, source_frame_sequence: snap.source_frame_sequence + 50, session_time_s: snap.session_time_s + 60, observed_at: realNow() / 1000 });   // 復帰後の全車snapshot（実の受信経路）
  recs = ledger();
  const said = spoken().filter(x => /答え合わせ/.test(x));
  ck('R5 2周後に一度だけ答え合わせを話す（給油の予定と実際・入った周）。前後が取れていない時は前後に触れない', recs[0].status === 'reconciled' && said.length === 1 && /給油は予定/.test(said[0]) && /入ったのは/.test(said[0]), { st: recs[0].status, said });
  await feedTel(lapNow + 3, fuelNow + 10 - FC.burn * 3, 1050);
  ck('R6 答え合わせは繰り返さない', spoken().filter(x => /答え合わせ/.test(x)).length === 1);
  ck('E1 実renderer実行中にJSエラーなし', h.state.errors.length === 0, h.state.errors.slice(0, 3));
  console.log(`\n=== 322 undercut ledger: ${pass} passed, ${fail} failed ===`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });
