#!/usr/bin/env node
'use strict';
// B314 Owner 2026-11-29：燃料容量は今回のsessionの許可容量が正本。Desktop側（実renderer全体）で、
//   前のsessionの値・過去の記録・申告・物理容量が、今回の上限として扱われないこと。数値は検査用の例。
const H = require('./tests-fullrenderer-harness.js');
let pass = 0, fail = 0;
const ck = (n, ok, d) => { (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 700))); ok ? pass++ : fail++; };
const base = { track: 'Sebring', player_car_model: 'GT3', player_car_class: 'GT3', series_id: 447, season_id: 1, race_week: 5, is_fixed_setup: true, current_session_type: 'Race', current_session_num: 2 };
(async () => {
  const h = H.boot({});
  await h.sleep(300); h.enterRace({});
  const note = () => h.w.eval('buildFuelAuthorityNote(true)');
  const facts = () => note().split('\n')[3] || '';   // 値の行（見出しの次）
  const info = async extra => { await h.bridge({ type: 'session_info', data: { ...base, ...extra } }); await h.sleep(50); };
  const say = text => h.w.eval('captureConfirmedFuelCapacity(' + JSON.stringify(text) + ')');
  await info({ physical_tank_capacity_l: 100, session_fuel_limit_ratio: 0.5, effective_fuel_capacity_l: 50 });
  ck('D1 今回の許可容量50Lが正本', /effective_session_fuel_capacity_l=50(?![0-9])/.test(facts()) && !/=unavailable/.test(facts()), facts());
  say('満タンは100リットルだよ');
  ck('D2 申告で今回の公式の上限を上書きしない', /confirmed_bop_tank_capacity_l=50(?![0-9])/.test(note()) && !/=100 \/ confirmed|confirmed_bop_tank_capacity_l=100/.test(note()), facts());
  await info({ physical_tank_capacity_l: 100, season_id: 2 });   // 次のsession：許可割合が取れない
  const body = facts();
  ck('D3 次のsessionで許可容量が取れない：前の50Lを残さず、物理100Lを上限にしない',
    /effective_session_fuel_capacity=unavailable/.test(body) && !/effective_session_fuel_capacity_l=/.test(body) && !/confirmed_bop_tank_capacity_l=/.test(body), body);
  ck('D4 指示文が、未取得時に物理容量・過去の値を今回の上限にしないと定める', /physical_tank_capacity_lを今回の上限にするな/.test(note()));
  say('満タンは60リットル');
  const said = facts();
  ck('D5 未取得の時の申告は、出所つきの暫定値', /confirmed_bop_tank_capacity_l=60(?![0-9])/.test(said) && /confirmed_bop_tank_capacity_source=driver_reported_this_session_provisional/.test(said), said);
  await info({ physical_tank_capacity_l: 100, season_id: 2, track: 'Sebring International' });
  ck('D6 許可容量が無い受信が続いても、本人の申告は消さない', /confirmed_bop_tank_capacity_l=60(?![0-9])/.test(note()), facts());
  await info({ physical_tank_capacity_l: 100, session_fuel_limit_ratio: 1, effective_fuel_capacity_l: 100, season_id: 2 });
  const full = facts();
  ck('D7 公式の値（100%＝100L）が届いたら申告より優先し、暫定の表示を外す', /effective_session_fuel_capacity_l=100(?![0-9])/.test(full) && /confirmed_bop_tank_capacity_l=100(?![0-9])/.test(full) && !/provisional|=unavailable/.test(full), full);
  // 同じ条件の過去記録（前のsessionで取れた値）は、暫定・出所つき。
  h.w.eval('fuelCapacityConfirmedThisSession=null;fuelCapacityConfirmedSource=null;');
  await info({ physical_tank_capacity_l: 100, season_id: 2 });
  const past = facts();
  ck('D8 過去の記録は previous_record の暫定値', /confirmed_bop_tank_capacity_source=previous_record_provisional/.test(past) && /effective_session_fuel_capacity=unavailable/.test(past), past);
  ck('D9 燃料ウィンドウの計算は今回の許可容量だけを使う（過去の値で計算しない）',
    h.w.eval('(()=>{const f=fuelWindowInputs({fuel:20,lap:3});return f?f.capacity_l:"none"})()') === null,
    h.w.eval('JSON.stringify(fuelWindowInputs({fuel:20,lap:3}))'));
  // R-B314-12：許可容量が未取得の燃料警告と端末内の回答で、設定量（0Lや必要量の全部）を言わない。
  const spoken = () => h.diag(/UTTERANCE_FINAL/).filter(t => /outcome=spoken/.test(t)).map(t => (t.match(/tts_text="([^"]*)"/) || [])[1]);
  h.set('voiceOn', true); h.set('sel', 'LunaJP'); const before = spoken().length;
  await h.live({ lap: 20, fuel: 4, cust_id: 7, session_type: 'Race', on_track: true, on_pit_road: false }, { race: 'sub:2002', lap: 20, fuel: 4 });
  const snap = h.raceSnap({ race: 'sub:2002', lap: 20, fuel: 4 });
  await h.bridge({ bridge_process_epoch: snap.bridge_process_epoch, canonical_snapshot_id: snap.snapshot_id, canonical_snapshot_sequence: snap.snapshot_sequence, source_frame_sequence: snap.source_frame.sequence,
    type: 'radio', trigger: 'fuel_strategy_warning', prio: 0, fuel_band: 'critical', fuel: 4, margin_l: -100.5, add_fuel_l: 114.9, set_fuel_l: null, effective_capacity_l: null,
    message: 'Fuel short 100.5 liters. Pit this lap. Session fuel limit unknown, no set amount.', race_instance_id: 'sub:2002', session_num: 2 });
  const warning = () => h.diag(/UTTERANCE_FINAL/).filter(t => /kind=fuel_strategy_warning/.test(t));
  for (let i = 0; i < 25 && !warning().some(t => /outcome=(?:spoken|dropped)/.test(t)); i++) { await h.sleep(120); for (const a of h.state.audios) { try { a.finish(); } catch (e) {} } }
  const warned = warning().join(' ');
  ck('D11 燃料警告：未取得は設定量を言わず、上限が取れていないと伝える（0Lや115Lを言わない）', /上限が取れていない/.test(warned) && !/(?<![\d.])0リットル|115|114|給油設定\d/.test(warned), warned);
  const card = require('./engineer-card.js');
  const live = { session_type: 'Race', fuel: 4, lap: 20, on_track: true, fuel_strategy: { pit_required: true, add_fuel_l: 114.9, set_fuel_l: null, capacity_verified: false, avg_fuel_per_lap: 3.8, required_fuel_l: 118.9, evaluated_fuel_l: 4 } };
  const plan = card.fuelPlan(live), pit = card.build({ topic: card.TOPIC.PIT_DECISION }, live, 'ja');
  ck('D12 端末内の回答：未取得は設定値を作らない', plan.set === null && !/115L|給油設定(?:は)?\d/.test(String(pit)), { plan: { add: plan.add, set: plan.set }, pit });
  ck('D13 上限が分かる時は従来どおり設定値を持つ', card.fuelPlan({ ...live, fuel_strategy: { ...live.fuel_strategy, set_fuel_l: 50, capacity_verified: true } }).set === 50);
  ck('D10 実行中に例外なし', h.state.errors.length === 0, h.state.errors.slice(0, 3));
  console.log('\n=== b314 fuel capacity desktop: ' + pass + ' passed, ' + fail + ' failed ===');
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('HARNESS_ERROR', e); process.exit(2); });
