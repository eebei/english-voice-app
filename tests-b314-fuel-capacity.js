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
  ck('D10 実行中に例外なし', h.state.errors.length === 0, h.state.errors.slice(0, 3));
  console.log('\n=== b314 fuel capacity desktop: ' + pass + ' passed, ' + fail + ' failed ===');
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('HARNESS_ERROR', e); process.exit(2); });
