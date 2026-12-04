#!/usr/bin/env node
'use strict';
// B314 #1・#2：本人finishまでの燃料判定と、給油後の再ピット案内の抑止。unit（11/25 Sebring の実数値）＋実renderer通し。
//   代替：TTS/Audio/WebSocket（harness）。未検証：実Bridgeのチェッカー周数の正確さ（実走で1周少ない区間あり）、実音声、実走。
const H = require('./tests-fullrenderer-harness.js');
const F = require('./desktop/fuel-finish.js');
const { fixture } = require('./tests-canonical-lifecycle');
let pass = 0, fail = 0;
const ck = (n, ok, d) => { (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 700))); ok ? pass++ : fail++; };
const E = (o) => F.evaluate(o);

// ── unit：Sebring 11/25 の実数値（field log の周内位置と debug の残量） ──
{
  const a = E({ fuel_l: 14.9, burn_l: 3.80, crossings: 4, lap_dist_pct: 0.26 });
  ck('U1 20:43:18 残14.9L・残り通過4・周内0.26：不足ではなく「ぎりぎり」（余り約0.7L。実際の本人finish残量は0.68L）', a.verdict === 'marginal' && Math.abs(a.margin_l - 0.68) < 0.35, a);
  const b = E({ fuel_l: 14.1, burn_l: 3.80, crossings: 4, lap_dist_pct: 0.463 });
  ck('U2 24秒後 残14.1L・周内0.46：余りはほぼ同じ（不足が増えたように見えない）', b.verdict === 'marginal' && Math.abs(b.margin_l - a.margin_l) < 0.4, { a: a.margin_l, b: b.margin_l });
  const c = E({ fuel_l: 45.2, burn_l: 3.80, crossings: 12, lap_dist_pct: 0.276 });
  ck('U3 20:27:08 給油直後 残45.2L・残り通過12：不足ではなく余り約0.7L（旧「0.5L足りない」）', c.verdict === 'marginal' && c.margin_l > 0 && c.margin_l < 1.2, c);
  ck('U4 周内位置が無ければ引かない（多めに見る）', Math.abs(E({ fuel_l: 15, burn_l: 3.8, crossings: 4 }).need_l - 15.2) < 1e-9 && E({ fuel_l: 15, burn_l: 3.8, crossings: 4, lap_dist_pct: 1.7 }).need_l === 15.2);
  ck('U5 余りが1周分以上＝enough／境界：ちょうど1周分はenough、わずかに下はmarginal', E({ fuel_l: 11.4 + 3.8, burn_l: 3.8, crossings: 3 }).verdict === 'enough' && E({ fuel_l: 11.4 + 3.79, burn_l: 3.8, crossings: 3 }).verdict === 'marginal');
  ck('U6 不足が節約で届く範囲（1周あたり7%以下）＝save／超える＝stop_needed', E({ fuel_l: 15.2 - 0.8, burn_l: 3.8, crossings: 4 }).verdict === 'save' && E({ fuel_l: 15.2 - 1.4, burn_l: 3.8, crossings: 4 }).verdict === 'stop_needed');
  ck('U7 値が欠ける・残り周が無い＝unknown（数値を作らない）', [E({}), E({ fuel_l: 10, burn_l: 3.8, crossings: null }), E({ fuel_l: 10, burn_l: 0, crossings: 4 }), E({ fuel_l: 10, burn_l: 3.8, crossings: 0 })].every(r => r.verdict === 'unknown'));
  const m = F.postStopSentence(c, 'jp', null), s = F.postStopSentence(E({ fuel_l: 14.4, burn_l: 3.8, crossings: 4 }), 'jp', null);
  ck('U8 ぎりぎりの時は「足りる」と言い切らず、チェッカー増と節約の次の行動を添える', /ぎりぎり/.test(m) && /1周増えると足りない/.test(m) && /節約/.test(m) && !/このままゴールまで足りる/.test(m), m);
  ck('U9 節約で届く時は再ピットを勧めず、1周あたりの節約量を言う', /節約で届く/.test(s) && /1周あたり約0\.20L/.test(s) && !/入る必要がある/.test(s), s);
  // R-B315-5：中心の予測が「節約で届く」でも、1周増えた場合の不足を落とさない（検査の再生の実数値）。
  const lost = E({ fuel_l: 28.4, burn_l: 2.9, crossings: 11, crossings_upper: 12, lap_dist_pct: 0.99 });
  const lt = F.postStopSentence(lost, 'jp', null);
  ck('U9b 1周増えると節約で届かない時は、不足量を言い、もう一度入らないと言い切らない', lost.verdict === 'save' && lost.upper.verdict === 'stop_needed' && /3\.5L足りず/.test(lt) && /節約だけでは届かないかもしれない/.test(lt) && !/もう一度入らず|節約でいこう/.test(lt), lt);
  const upperSave = { ready: true, verdict: 'save', margin_l: -0.2, save_per_lap_l: 0.02, upper: { ready: true, verdict: 'save', margin_l: -1.5, save_per_lap_l: 0.15 } };
  const us = F.postStopSentence(upperSave, 'jp', null);
  ck('U9c 1周増えても節約で届く時は、その場合の不足と節約量を言う', /1\.5L足りない/.test(us) && /0\.15L/.test(us) && !/もう一度入る/.test(us), us);
  const prog = F.saveProgress(lost), pt = F.saveProgressSentence(prog, null, 'jp');
  ck('U9d 給油後の節約の進捗でも、1周増える側の不足を落とさない', prog.kind === 'save' && /1周増えると約3\.5L足りず/.test(pt), pt);
  const marginalOver = F.postStopSentence({ ready: true, verdict: 'marginal', margin_l: 0.5, upper: { ready: true, verdict: 'stop_needed', margin_l: -3.0 } }, 'jp', null);
  ck('U9e 予測どおりなら届くが1周増えると節約で届かない時もそう言う', /節約だけでは届かないかもしれない/.test(marginalOver) && !/節約していこう/.test(marginalOver), marginalOver);
  const rs = (v, extra = {}) => F.repitSuppression({ refuels_done: 1, result: v ? { ready: true, verdict: v } : null, kind: 'undercut_proposal', ...extra });
  ck('U10 給油後の再ピット抑止：能動の追越し提案は enough/marginal/save/unknown で抑止、stop_needed は抑止しない。給油前・長耐久の複数回停止は対象外', ['enough', 'marginal', 'save', null].every(v => !!rs(v)) && rs('stop_needed') === null && F.repitSuppression({ refuels_done: 0, result: { ready: true, verdict: 'enough' } }) === null && rs('enough', { multi_stop: true }) === null);
  const pl = (extra) => F.repitSuppression({ refuels_done: 1, kind: 'initial_strategy_plans', result: { ready: true, verdict: 'marginal', margin_l: 1 }, ...extra });
  ck('U10b R-B314-2：必須給油回数が未達（Driver訂正で2回・1回済）は抑止しない。達していれば抑止', pl({ refuels_required: 2 }) === null && !!pl({ refuels_required: 1 }) && F.repitSuppression({ refuels_done: 1, refuels_required: 2, kind: 'undercut_proposal', result: { ready: true, verdict: 'enough' } }) === null);
  const up = (verdict, margin_l, v = 'enough', m0 = 3.52) => ({ result: { ready: true, verdict: v, margin_l: m0, upper: { ready: true, verdict, margin_l } } });
  ck('U10c 監督11/27：停止の要否は中心予測。上側だけの不足（節約で届く／届かないの両方）は再ピット案内にせず抑止。中心予測が stop_needed なら通す',
    !!pl(up('save', -0.29)) && !!F.repitSuppression({ refuels_done: 1, kind: 'undercut_proposal', ...up('save', -0.29) }) && !!pl(up('stop_needed', -2.9, 'marginal', 0.1)) && !!F.repitSuppression({ refuels_done: 1, kind: 'undercut_proposal', ...up('stop_needed', -2.9) }) && pl(up('stop_needed', -6.0, 'stop_needed', -2.9)) === null);
  ck('U10d R-B314-2：燃費不明(unknown)は、基準案などPlanの案内を抑止しない', pl({ result: null }) === null && pl({ result: { ready: false, verdict: 'unknown' } }) === null);
}

// ── unit：節約中の目標と進み具合（監督11/27：停止を出さず保留している不足を黙らせない） ──
{
  // 残14.4L・通過4・周内0：必要15.2L＝0.8L不足 → 1周あたり0.2L節約 → 目標3.60L/周（手計算）
  const p = F.saveProgress(E({ fuel_l: 14.4, burn_l: 3.8, crossings: 4 }));
  ck('S1 中心予測の節約：不足0.8Lと目標3.60L/周を出す', p.kind === 'save' && Math.abs(p.short_l - 0.8) < 1e-9 && Math.abs(p.target_l - 3.6) < 1e-9, p);
  // 残15.5L・通過4：中心は+0.3L。上側5回なら19.0L必要＝3.5L不足（7%超）
  const u = F.saveProgress(E({ fuel_l: 15.5, burn_l: 3.8, crossings: 4, crossings_upper: 5 }));
  ck('S2 予測どおりなら届き、1周増だけ不足：上側の不足と目標3.10L/周（節約で届かない側）', u.kind === 'upper_over' && Math.abs(u.short_l - 3.5) < 1e-9 && Math.abs(u.target_l - 3.1) < 1e-9, u);
  ck('S3 不足なし＝clear／中心で節約でも届かない＝null（停止の案内が受け持つ）', F.saveProgress(E({ fuel_l: 20, burn_l: 3.8, crossings: 4 })).kind === 'clear' && F.saveProgress(E({ fuel_l: 12, burn_l: 3.8, crossings: 4 })) === null);
  const due = F.saveProgressDue, base = { kind: 'save', target_l: 3.6, lap: 10 };
  ck('S4 同じ目標は繰り返さない：次の周は黙り、3周後・目標0.05以上の変化・種類の変化で言う', !due(base, { kind: 'save', target_l: 3.62 }, 11) && due(base, { kind: 'save', target_l: 3.6 }, 13) && due(base, { kind: 'save', target_l: 3.54 }, 11) && due(base, { kind: 'clear' }, 11) && !due({ kind: 'clear', lap: 10 }, { kind: 'clear' }, 20) && !due(null, { kind: 'clear' }, 1));
  const t = F.saveProgressSentence(p, 3.75, 'jp'), en = F.saveProgressSentence(p, null, 'en');
  ck('S5 文言：不足・目標・前の周の実績。実績不明なら数値を作らない', /約0\.8L足りない/.test(t) && /3\.60L以内/.test(t) && /前の周は3\.75L/.test(t) && /3\.60 L/.test(en) && !/Last lap/.test(en), { t, en });
}

// ── unit：境界で1周増える可能性（Sebring 20:28:38：予測通過10、実際11） ──
{
  const base = E({ fuel_l: 42.25, burn_l: 3.805, crossings: 10, lap_dist_pct: 0.023 });
  const up = E({ fuel_l: 42.25, burn_l: 3.805, crossings: 10, crossings_upper: 11, lap_dist_pct: 0.023 });
  ck('U11 予測値だけなら「足りる（余裕4.3L）」だが、実際（通過11）の余りは約0.5L', base.verdict === 'enough' && base.margin_l > 4 && up.upper && Math.abs(up.upper.margin_l - 0.49) < 0.2, { base: base.margin_l, up: up.upper && up.upper.margin_l });
  const t = F.postStopSentence(up, 'jp', null);
  ck('U12 1周増える可能性がある時は「足りる」と言い切らず、増えた場合の余裕と節約を伝える', /1周増える可能性/.test(t) && /約0\.5L/.test(t) && /節約/.test(t) && !/このままゴールまで足りる/.test(t), t);
  const short = F.postStopSentence(E({ fuel_l: 40.0, burn_l: 3.805, crossings: 10, crossings_upper: 11, lap_dist_pct: 0.023 }), 'jp', null);
  ck('U13 増えた場合に不足する時は、不足量と節約を伝える', /1周増える可能性/.test(short) && /足りない/.test(short), short);
  ck('U14 上側が無い・予測値以下なら従来の判定。上側でも余りが1周以上あれば「足りる」', !E({ fuel_l: 42, burn_l: 3.8, crossings: 10, crossings_upper: 10 }).upper && /このままゴールまで足りる/.test(F.postStopSentence(E({ fuel_l: 55, burn_l: 3.8, crossings: 10, crossings_upper: 11 }), 'jp', null)));
  const mem = require('./desktop/session-memory.js');
  const live = { fuel: 42.25, lap_dist_pct: 0.023, on_track: true, finish_crossings_authority: 10, fuel_strategy: { strict_clean_avg_fuel_per_lap: 3.805, strict_clean_laps_sampled: 3, avg_fuel_per_lap: 3.805 } };
  const m = (mem.fuelPlanningEstimate || (globalThis.PitwallSessionMemory && globalThis.PitwallSessionMemory.fuelPlanningEstimate));
  const a = m(live, null, Date.now()), b = m({ ...live, timed_finish_forecast: { crossings_upper: 11 } }, null, Date.now());
  ck('U15 燃料質問の見積も、上側がある時は多い側の周数で必要量を出す', a.crossings === 10 && b.crossings === 11 && b.required_l > a.required_l && b.distance_basis === 'bridge_finish_crossings_upper', { a: a.crossings, b: b.crossings });
}

// ── 実renderer ──
const RID = 'sub:90368840';
let cseq = 1000;
async function tel(h, { lap, fuel, pct, crossings, upper }) {
  const sock = h.state.sockets[h.state.sockets.length - 1]; const send = m => sock.onmessage({ data: JSON.stringify(m) });
  if (!h.__connected) { send({ type: 'connected', schema_version: 1, bridge_process_epoch: 'epoch-a' }); h.__connected = true; }
  const seq = ++cseq;
  const s = fixture({ epoch: 'epoch-a', seq, frame: 100 + seq, race: RID, session: 2, decision: null, lap, proof: null, attempt: null, allowed: false });
  s.current_facts.current_lap = lap; s.current_facts.fuel_level_l = fuel; s.current_facts.lap_dist_pct = pct; s.current_facts.on_pit_road = false;
  s.finish.remaining_after_current = crossings - 1; s.finish.remaining_sf_crossings = crossings;
  s.recommendations = Object.assign({}, s.recommendations, { fuel_strategy: { avg_fuel_per_lap: 3.8, strict_clean_avg_fuel_per_lap: 3.8, strict_clean_laps_sampled: 5 } });
  s.continuity.stable_scope = { race_instance_id: RID, session_num: 2, driver_id: 7 };
  send(s);
  await h.bridge({ type: 'telemetry_live', lap, fuel, lap_dist_pct: pct, timed_finish_forecast: upper ? { crossings_upper: upper } : null, cust_id: 7, session_type: 'Race', session_num: 2, track: 'Sebring International Raceway', car_model: 'GT3', on_track: true, on_pit_road: false, race_instance_id: s.race_instance_id, bridge_process_epoch: s.bridge_process_epoch, canonical_snapshot_id: s.snapshot_id, canonical_snapshot_sequence: s.snapshot_sequence, source_frame_sequence: s.source_frame.sequence });
  await h.sleep(20);
  return s;
}
const finals = h => h.diag(/UTTERANCE_FINAL/).filter(t => /outcome=spoken/.test(t)).map(t => (t.match(/tts_text="([^"]*)"/) || [])[1]);
const settle = async h => { for (let i = 0; i < 4; i++) { await h.sleep(60); for (const a of h.state.audios) { try { a.finish(); } catch (e) {} } } };

(async () => {
  const h = H.boot({ root: __dirname, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok-u1' }, user: { id: 'u1', isMember: true, displayName: 'T' } });
  await h.sleep(300);
  h.enterRace({ race: RID, track: 'Sebring International Raceway', car: 'Mercedes-AMG GT3 2020' }); h.set('voiceOn', true); h.__connected = true;   // enterRace が同じepochで接続済み
  h.ev('observedBurnPerLap=function(){return 3.8}');   // 燃費の観測値（周ごとの減少の観測は tests-fuel-window-e2e が担当）
  const postPit = async (fuel, pct, crossings, completions) => {
    await tel(h, { lap: 12, fuel, pct, crossings });
    h.ev('ownPitObserver.completions=' + completions + '; postPitFuel.pendingFor=' + completions + '; postPitFuel.announcedFor=0;');
    h.ev('maybePostPitFuelUpdate(lastTelemetry)'); await settle(h);
    return finals(h).slice(-3).join('');
  };
  ck('E0 実のBridge入口で燃料・周内位置・残り通過が揃う', (await tel(h, { lap: 12, fuel: 45.2, pct: 0.276, crossings: 12 }), JSON.parse(h.ev('JSON.stringify(fuelWindowInputs(lastTelemetry))'))).crossings === 12, h.ev('JSON.stringify(fuelWindowInputs(lastTelemetry))'));
  const t1 = await postPit(45.2, 0.276, 12, 1);
  ck('E1 Sebring給油直後（残45.2L）：「足りない・追加」ではなく、ぎりぎりと節約の次の行動を話す', /ぎりぎり/.test(t1) && !/足りない、もう一度/.test(t1), t1);
  // 給油後（completions=1）：節約で届く間は、旧い入庫案・戦略コールを話さない
  const snap = await tel(h, { lap: 13, fuel: 41.6, pct: 0.2, crossings: 11 });
  const radio = async (trigger) => { const n = finals(h).length, d = h.diag(/REPIT_SUPPRESSED/).length; h.ev('injectRadio(' + JSON.stringify({ trigger, bridge_process_epoch: snap.bridge_process_epoch, canonical_snapshot_id: snap.snapshot_id, canonical_snapshot_sequence: snap.snapshot_sequence, race_instance_id: RID, session_num: 2, source_frame_sequence: snap.source_frame.sequence, selected_plan: 'A', strategy_options: { plan_a: { available: true, target_lap: 23, set_fuel_l: 1 }, plan_b: {} } }) + ')'); await settle(h); return { spoken: finals(h).slice(n).join(''), sup: h.diag(/REPIT_SUPPRESSED/).length - d }; };
  {
    const r = await radio('initial_strategy_plans');
    ck('E2 給油後・節約で届く：未承認の基準案（旧い「23周目にピット、給油1L」型）は話さず、抑止理由が診断に残る', r.spoken === '' && r.sup === 1, r);
  }
  // R-B314-4：実走 11/25 20:26:38（残46.147L・通過12・給油1回）のBridge自動確定decisionは話さない
  {
    const s = await tel(h, { lap: 12, fuel: 46.147, pct: 0.05, crossings: 12 }); Object.assign(snap, s);
    const r = await radio('strategy_plan_decision');
    ck('E2f 実走u73の値：給油直後の自動確定decision「23周目にピット、給油設定1リットル」は話さない', r.spoken === '' && r.sup === 1 && h.diag(/REPIT_SUPPRESSED\] kind=strategy_plan_decision/).length === 1, { r, fi: h.ev('JSON.stringify(fuelWindowInputs(lastTelemetry))') });
    Object.assign(snap, await tel(h, { lap: 13, fuel: 41.6, pct: 0.2, crossings: 11 }));
  }
  // 箱コールは燃料の予測で黙らせない。配達(accept)まで必ず通る
  h.ev("window.__acc=0; window.__oacc=boxAuthorityTransport.accept; boxAuthorityTransport.accept=function(d){window.__acc++; return window.__oacc.apply(this,arguments);};");
  ck('E2a 配達の受付(accept)を観測できる', h.ev('boxAuthorityTransport.accept!==window.__oacc') === true);
  const boxProbe = async (label) => { const a0 = h.ev('window.__acc'), d = h.diag(/REPIT_SUPPRESSED\] kind=strategy_plan_box_call/).length; await radio('strategy_plan_box_call'); ck('E2b ' + label + '：箱コールは配達の受付(accept)まで届き、抑止されない', h.ev('window.__acc') - a0 === 1 && h.diag(/REPIT_SUPPRESSED\] kind=strategy_plan_box_call/).length === d, { acc: h.ev('window.__acc') - a0, d: h.diag(/REPIT_SUPPRESSED/).slice(-3) }); };
  await boxProbe('給油後・節約で届く');
  const passes = async () => { const a = await radio('initial_strategy_plans'), b = await radio('strategy_plan_decision'); return { ok: a.sup === 0 && b.sup === 0 && h.ev('postServiceRepitSuppressed(lastTelemetry,"strategy_plan_decision")') === null, a, b }; };
  {
    // (a) Driver訂正で給油2回必須・1回済 → 基準案も自動確定decisionも抑止しない
    h.ev("window.__orr=currentRaceRules; currentRaceRules=function(){ return {applies:true, refuels_required:2, source:'driver_correction'}; };");
    const ra = await passes();
    ck('E2c (a) 必須給油2回・1回済：基準案も自動確定decisionも抑止しない（実入口）', ra.ok, ra);
    await boxProbe('(a) 必須給油2回');
    const n = h.state.ws.length; h.ev('refuelRequirementSent=null; publishRefuelRequirement(lastTelemetry); publishRefuelRequirement(lastTelemetry);');
    const sent = h.state.ws.slice(n).map(x => JSON.parse(x)).filter(x => x.cmd === 'refuel_requirement');
    ck('E2g 必須給油回数（Driver訂正）はrace/session付きでBridgeへ1回だけ渡る', sent.length === 1 && sent[0].refuels_required === 2 && sent[0].race_instance_id === RID && sent[0].session_num === 2, sent);
    h.ev('currentRaceRules=window.__orr;');
    const n2 = h.state.ws.length; await tel(h, { lap: 13, fuel: 41.6, pct: 0.2, crossings: 11 });
    ck('E2h 値が変わった次のtelemetryで、実入口から送り直される', h.state.ws.slice(n2).some(x => /"cmd":"refuel_requirement"/.test(x) && !/"refuels_required":2/.test(x)), h.state.ws.slice(n2).filter(x => /refuel_requirement/.test(x)));
    // (b) 予測はmarginalで、上側1周増は節約で届く → 抑止（R-B314-5）／節約でも届かない → 通す
    Object.assign(snap, await tel(h, { lap: 13, fuel: 40.0, pct: 0.023, crossings: 10, upper: 11 }));
    const snapS = h.ev('JSON.stringify(window.PitwallFuelFinish.evaluate(fuelWindowInputs(lastTelemetry)))');
    ck('E2i (b) 上側の不足が節約で届く：基準案・自動確定decision・追越し提案を抑止', JSON.parse(snapS).upper.verdict === 'save' && ['initial_strategy_plans', 'strategy_plan_decision', 'undercut_proposal'].every(k => !!h.ev('postServiceRepitSuppressed(lastTelemetry,"' + k + '")')), snapS);
    Object.assign(snap, await tel(h, { lap: 13, fuel: 38.0, pct: 0.023, crossings: 10, upper: 11 }));
    const snapB = h.ev('JSON.stringify(window.PitwallFuelFinish.evaluate(fuelWindowInputs(lastTelemetry)))');
    ck('E2d 監督11/27：中心は届き上側だけ節約でも届かない → 再ピット案内は出さない（注意は節約の進捗で伝える）', JSON.parse(snapB).verdict !== 'stop_needed' && JSON.parse(snapB).upper.verdict === 'stop_needed' && ['initial_strategy_plans', 'strategy_plan_decision', 'undercut_proposal'].every(k => !!h.ev('postServiceRepitSuppressed(lastTelemetry,"' + k + '")')), snapB);
    // (c) 燃費不明
    h.ev('window.__ob=observedBurnPerLap; observedBurnPerLap=function(){return null};');
    Object.assign(snap, await tel(h, { lap: 13, fuel: 40.0, pct: 0.023, crossings: 10 }));
    const rc = await passes();
    ck('E2e (c) 燃費不明：基準案などPlanの案内は抑止しない／追越し目的の能動提案は裏付けが無いので抑止', rc.ok && /unknown/.test(String(h.ev('postServiceRepitSuppressed(lastTelemetry,"undercut_proposal")'))), h.ev('JSON.stringify(fuelWindowInputs(lastTelemetry))'));
    await boxProbe('(c) 燃費不明');
    h.ev('observedBurnPerLap=window.__ob;');
    await tel(h, { lap: 13, fuel: 41.6, pct: 0.2, crossings: 11 });
  }
  const sup = h.ev('postServiceRepitSuppressed(lastTelemetry)');
  ck('E3 同じ状況で能動の追越し提案（undercut）も抑止対象', typeof sup === 'string' && /refuelled_no_second_stop/.test(sup), sup);
  const n3 = finals(h).length, d3 = h.diag(/REPIT_SUPPRESSED\] kind=undercut_proposal/).length;
  h.ev("maybeProposeUndercut({undercut_forecast:{calc_id:'x'}},'lap')"); await settle(h);
  ck('E3b 実の能動提案の入口でも抑止される（計算内容に関係なく話さない）', finals(h).length === n3 && h.diag(/REPIT_SUPPRESSED\] kind=undercut_proposal/).length === d3 + 1, h.diag(/REPIT_SUPPRESSED/).slice(-2));
  // 真の不足（節約でも届かない）：抑止しない・不足を話す
  const t4 = await postPit(20.0, 0.1, 12, 2);
  ck('E4 節約でも届かない不足は握り潰さず「もう一度入る必要がある」と話す', /もう一度入る必要がある/.test(t4), t4);
  ck('E5 節約でも届かない時は、再ピット案内の抑止を解除する', h.ev('postServiceRepitSuppressed(lastTelemetry)') === null, h.ev('postServiceRepitSuppressed(lastTelemetry)'));
  const t6 = await postPit(14.4, 0.0, 4, 3);
  ck('E6 節約で届く不足は「節約で届く」と話し、再ピットを勧めない', /節約で届く/.test(t6.split('。').slice(-4).join('。')) , t6);
  // 実入口：Bridgeのtelemetry_liveに上側の通過回数が載る → 給油完了の一言が「足りる」と言い切らない
  {
    h.ev('ownPitObserver.completions=0');
    const s7 = await tel(h, { lap: 13, fuel: 42.25, pct: 0.023, crossings: 10, upper: 11 });
    h.ev('ownPitObserver.completions=4; postPitFuel.pendingFor=4; postPitFuel.announcedFor=0; maybePostPitFuelUpdate(lastTelemetry)'); await settle(h);
    const t7 = finals(h).slice(-3).join('');
    ck('E9 実のBridge入口の上側予測（通過10→11の可能性）が、給油完了の一言へ反映される', /1周増える可能性/.test(t7) && h.ev('fuelWindowInputs(lastTelemetry).crossings_upper') === 11, { t7, fi: h.ev('JSON.stringify(fuelWindowInputs(lastTelemetry))') });
  }
  // 節約の進捗：給油後の一言の後、周ごとに変化があれば短く伝える（実のtelemetry→実の発話）
  {
    // R-B314-8：telemetryを流すだけ（製品の本番呼出しを通す。直接呼ばない）
    const lapTel = async (lap, fuel, crossings) => { await tel(h, { lap, fuel, pct: 0.01, crossings }); await settle(h); };
    const spoken = () => h.diag(/SAVE_PROGRESS\]/);
    h.ev('ownPitObserver.completions=0; saveWatch.key=""; saveWatch.prev=null;');
    await lapTel(5, 40.0, 11);
    ck('E10a 給油前は節約の進捗を話さない', spoken().length === 0, spoken());
    h.ev('ownPitObserver.completions=5; postPitFuel.pendingFor=5; postPitFuel.announcedFor=0;');
    await lapTel(6, 37.4, 10);   // 必要37.96L＝0.56L不足（給油後の一言も本番の経路から）
    const first = finals(h).slice(-3).join('');
    await lapTel(7, 33.6, 9);                       // 必要34.16L＝0.56L不足（目標ほぼ同じ）→ 直後は繰り返さない
    ck('E10b 給油直後の一言で節約を伝え、次の周は同じことを繰り返さない', /節約で届く/.test(first) && spoken().length === 0, { first, s: spoken() });
    await lapTel(8, 29.2, 8);                       // 必要30.36L＝1.16L不足（目標3.65：3.74から0.05以上厳しい）
    const s8 = finals(h).slice(-4).join('');
    ck('E10c 目標が厳しくなった周は、不足・目標・前の周の実績を話す', spoken().length === 1 && /約1\.2L足りない/.test(s8) && /3\.65L以内/.test(s8) && /前の周は4\.40L/.test(s8), { s8, s: spoken() });
    await lapTel(9, 26.9, 7);                       // 必要26.56L＝余り0.34L
    ck('E10d 節約が足りた周は一度だけ「届く見込み」と伝える', spoken().length === 2 && /節約の分は足りた/.test(finals(h).slice(-3).join('')), finals(h).slice(-3));
    await lapTel(10, 23.1, 6);
    ck('E10e 足りた後は繰り返さない', spoken().length === 2, spoken());
    h.ev('window.__om=spontaneousMuted; spontaneousMuted=function(){return true};');
    await lapTel(11, 18.0, 5);
    ck('E10f Driverが黙ってと言った間は進捗を話さない', spoken().length === 2, spoken());
    h.ev('spontaneousMuted=window.__om;');
  }
  // 本人finish後：このレースの燃料の振り返りは保存結果から（ライブ値で「入る必要がある」と言わない）
  {
    const ask = async q => { const n = h.diag(/LOCAL_INTENT_ROUTE/).length, m = finals(h).length; await h.say(q); await settle(h); return { route: h.diag(/LOCAL_INTENT_ROUTE/).slice(n).join(' '), said: finals(h).slice(m).join('') }; };
    const before = await ask('このレースの燃料どうだった？');
    ck('E11a finish前（保存結果が無い）は振り返り回答にしない', !/finish_fuel_review/.test(before.route), before);
    await h.bridge({ type: 'session_summary', is_race: true, session_type: 'Race', event_type: 'Race', race_instance_id: RID, session_num: 2, cust_id: 7, track: 'Sebring International Raceway', car_model: 'GT3', checker_fuel_l: 0.68, avg_fuel_per_lap: 3.78, strict_clean_avg_fuel_per_lap: 3.78, strict_clean_laps_sampled: 8, completed_laps: 23, total_laps: 23, pit_events: [{ fuel_added_l: 36.83, entry_lap: 11, exit_lap: 12 }] });
    await settle(h);
    const fact = await ask('ゴールの時、燃料どれくらい残ってた？');
    ck('E11b finish後の残量の質問は保存結果（残0.68L・平均3.78L・11周目の給油）で答える', /finish_fuel_review/.test(fact.route) && /0\.68L/.test(fact.said) && /3\.78L/.test(fact.said) && /11周目/.test(fact.said) && !/足りない|入る必要/.test(fact.said), fact);
    const review = await ask('今回のレース、燃料の振り返りして');
    ck('E11c 振り返りの相談は定型にもライブの燃料回答にもしない（会話経路：tests-b314-finish-review-e2e）', !/LOCAL_INTENT_ROUTE/.test(review.route) && !/ゴール時の残量は|足りない|入る必要/.test(review.said), review);
    const past = await ask('前回のレースの燃料は？');
    ck('E11d 過去レースの質問は今回の保存結果で置き換えない', !/finish_fuel_review/.test(past.route), past);
  }
  // WO-019（変異K18の代わりに優先度を直接固定）：指示を持たない保留中の燃料通知は、BOX(P1)を押しのけない
  {
    h.ev("window.__sp=[]; window.__os=speak; speak=function(t,o){window.__sp.push({kind:o&&o.kind,prio:o&&o.prio,text:t}); return window.__os.apply(this,arguments);};");
    const s = await tel(h, { lap: 13, fuel: 4.9, pct: 0.2, crossings: 3 });
    for (const trigger of ['fuel_strategy_warning', 'fuel_warning']) h.ev('injectRadio(' + JSON.stringify({ trigger, fact_only: true, fuel: 4.9, margin_l: -6, set_fuel_l: null, pit_required: false, safety_override: null, prio: 1, execution_hold: 'held', message: 'Fuel 4.9. Execution held.', bridge_process_epoch: s.bridge_process_epoch, canonical_snapshot_id: s.snapshot_id, canonical_snapshot_sequence: s.snapshot_sequence, race_instance_id: RID, session_num: 2, source_frame_sequence: s.source_frame.sequence }) + ')');
    await settle(h);
    const sp = h.ev('JSON.stringify(window.__sp)'), rows = JSON.parse(sp).filter(r => /燃料残り4\.9/.test(r.text));
    ck('E12 保留中の燃料通知は手続き優先度より上げない（BOXの再生を切らない）', rows.length >= 1 && rows.every(r => r.prio >= h.ev('SPEAK_PRIO.P2_PROCEDURE')), sp);
    h.ev('speak=window.__os;');
  }
  h.ev('ownPitObserver.completions=0');
  ck('E7 給油前（給油未確認）は抑止しない', h.ev('postServiceRepitSuppressed(lastTelemetry)') === null);
  ck('E8 実行中に例外なし', h.state.errors.length === 0, h.state.errors.slice(0, 3));
  console.log('\n=== fuel finish: ' + pass + ' passed, ' + fail + ' failed ===');
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('HARNESS_ERROR', e); process.exit(2); });
