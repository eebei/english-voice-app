#!/usr/bin/env node
'use strict';
// 321（Owner 2026-12-20）：耐久の診断文を無線に出さない／給油直後は総不足だけで再入庫を言わない。
// 八木さんの「151L足りない」は元ログが無いため再現仮説。ここは合成値での検査。
const H = require('./tests-fullrenderer-harness.js');
const F = require('./desktop/fuel-finish.js');
const W = require('./desktop/fuel-window.js');
let pass = 0, fail = 0;
const ck = (n, ok, d) => { console.log((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 500))); ok ? pass++ : fail++; };
const E = o => F.evaluate(o);
const win = (res, cap, lap, crossings) => W.forecast({ lap, fuel_l: res.fuel_l, burn_l: res.burn_l, crossings, capacity_l: cap, lap_dist_pct: 0, margin_l: res.burn_l });
const say = (input, cap, multi, lap = 30, lang = 'jp') => {
  const res = E(input), st = F.stintAfterStop(res, { multi_stop: multi, capacity_l: cap });
  return st ? F.stintSentence(st, cap ? win(res, cap, lap, input.crossings) : null, lang) : F.postStopSentence(res, lang, null);
};
// 残100L・3.0L/周・残り通過70：総不足110L（容量104L超）
const two = say({ fuel_l: 100, burn_l: 3.0, crossings: 70 }, 104, true);
ck('P1 複数停止の給油直後：総不足を言わず、残り周回と次の窓（届かなければ給油の期限）を言う', /残り約33周/.test(two) && /遅くとも\d+周目の見込み/.test(two) && !/入る必要|足りない/.test(two), two);
// 残100L・残り通過60：不足80L（一回で埋まる）→ 窓の見込み
const one = say({ fuel_l: 100, burn_l: 3.0, crossings: 60 }, 104, false);
ck('P2 残り1回：次のフューエルウインドーの周を「見込み」で言う', /残り約33周/.test(one) && /次のフューエルウインドーは\d+周目の見込み/.test(one) && /完走にはもう一度給油が要る/.test(one) && !/入る必要/.test(one), one);
const low = say({ fuel_l: 7, burn_l: 3.0, crossings: 60 }, 104, true);
ck('P3 今のタンクが2周分：直近の不足は従来どおり警告する', /もう一度入る必要がある/.test(low), low);
const splash = say({ fuel_l: 60, burn_l: 3.0, crossings: 22 }, 104, false);
ck('P4 小さな追加で済む不足（6L）は従来の案内のまま', /もう一度入る必要がある/.test(splash), splash);
const noCap = say({ fuel_l: 100, burn_l: 3.0, crossings: 70 }, null, true);
ck('P5 容量が未取得：残り周回だけ。窓の周と停止回数は言わない', noCap === '完走にはまだ給油が要る。この燃費なら残り約33周。', noCap);
const en = say({ fuel_l: 100, burn_l: 3.0, crossings: 60 }, 104, false, 30, 'en');
ck('P6 英語も同じ（expected / another stop を言い切らない）', /about 33 laps of fuel/.test(en) && /Next fuel window expected on lap/.test(en) && /need one more refuel to finish/.test(en) && !/another stop is needed/.test(en), en);
ck('P7 節約で届く・足りる判定には手を出さない', F.stintAfterStop(E({ fuel_l: 100, burn_l: 3.0, crossings: 34 }), { multi_stop: true, capacity_l: 104 }) === null);

// 検査Claudeの反証（2026-12-20）
const big = say({ fuel_l: 30, burn_l: 3.0, crossings: 25 }, 100, false);
ck('P8 給油後の大幅不足（45L・残り30L）でも、完走に給油が要る事実を残す', /完走にはもう一度給油が要る/.test(big) && /残り約9周/.test(big) && !/入る必要/.test(big), big);
const conf = F.stintSentence({ range_laps: 9, multi_stop: false }, { state: 'open' }, 'jp', 1);
ck('P9 設定の給油回数を済ませた後の不足は、設定との食い違いも言う', /設定の給油1回は済んだが、完走にはまだ給油が要る/.test(conf), conf);

ck('P10 設定の給油回数を済ませた後の不足（複数停止でない）は従来の案内', F.stintAfterStop(E({ fuel_l: 30, burn_l: 3.0, crossings: 25 }), { multi_stop: false, capacity_l: 100, conflict: true }) === null);

// 前戦の実績と今回の実測
const M = require('./desktop/session-memory.js');
{
  const id = { userId: 'u1', track: 'Monza', car: 'Porsche', raceFormat: 'timed', configuredDurationS: 10800 };
  const rec = (o) => Object.assign({ userId: 'u1', track: 'Monza', car: 'Porsche', raceFormat: 'timed', configuredDurationS: 10800, recordedAt: new Date(Date.now() - 86400000).toISOString(), pitEntryLap: 11, pitEvents: [{ entry_lap: 11 }], avgFuelPerLap: 2.85, fuelSampleBasis: 'strict_clean', race_instance_id: 'old' }, o);
  const a = M.previousRaceActuals([rec()], id, { ...id, raceInstanceId: 'now' });
  const line = M.previousComparisonLine(a, 2.95, 'ja');
  ck('M1 前戦の実測燃費と実際のピット周を、今回の実測と分けて言う', /前回の実測2\.85Lに対して今回2\.95Lで、0\.10L多い。/.test(line) && /前回の実際のピットは11周目。/.test(line) && !/ウインドー|見込み/.test(line), line);
  const cur = M.previousRaceActuals([rec(), rec({ race_instance_id: 'now', pitEntryLap: 30 })], id, { ...id, raceInstanceId: 'now' });
  ck('M2 今回のraceの記録を前回と取り違えない', cur && cur.pit_entry_lap === 11, cur);
  ck('M3 レースの長さが違う記録は比べない', M.previousRaceActuals([rec({ configuredDurationS: 3600 })], id, { ...id, raceInstanceId: 'now' }) === null);
  const many = M.previousRaceActuals([rec({ pitEntryLap: 96, pitEvents: [{ entry_lap: 32 }, { entry_lap: 64 }, { entry_lap: 96 }] })], id, { ...id, raceInstanceId: 'now' });
  ck('M6 前戦が複数停止なら、ピット周は言わず燃費だけ比べる', many.pit_entry_lap === null && !/ピット/.test(M.previousComparisonLine(many, 2.95, 'ja')), many);
  ck('M4 出所が弱い燃費（厳密クリーンでない）は比較に使わない', M.previousComparisonLine(M.previousRaceActuals([rec({ fuelSampleBasis: 'legacy_unverified' })], id, { ...id, raceInstanceId: 'now' }), 2.95, 'ja') === '');
  ck('M5 別のコースの記録は使わない', M.previousRaceActuals([rec({ track: 'Spa' })], id, { ...id, raceInstanceId: 'now' }) === null);
}

// デブリーフの一課題の引き継ぎ
const P = require('./desktop/pddp.js');
{
  const rec = (answer) => ({ owner_ref: 'o', race_instance_id: 'old', created_at: new Date(Date.now() - 86400000).toISOString(), scope: { track: 'Monza', car: 'Porsche' }, race_lesson: { kind: 'pace', source: 'measured' }, qa: [{ question: 'q', answer }] });
  const id = { ownerRef: 'o', raceId: 'now', track: 'Monza', car: 'Porsche', lang: 'ja' };
  const a = P.raceLessonBriefing([rec('第1シケインのブレーキ。')], id);
  ck('D1 次戦のブリーフィングは課題一つと本人の短い答えを引き継ぐ', /区間を一つ確認しよう。その時の答えは「第1シケインのブレーキ」。$/.test(a), a);
  ck('D2 長い話は添えない', !/その時の答え/.test(P.raceLessonBriefing([rec('あ'.repeat(31))], id)));
}

// ── 実renderer：給油直後の一言（実のBridge入口→実の音声キュー） ──
const { fixture } = require('./tests-canonical-lifecycle');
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
  h.enterRace({ race: RID, track: 'Sebring International Raceway', car: 'Mercedes-AMG GT3 2020' }); h.set('voiceOn', true); h.__connected = true;
  h.ev('observedBurnPerLap=function(){return 3.8}; lastFuelCapacityContext={effective_fuel_capacity_l:104}');
  await tel(h, { lap: 30, fuel: 100, pct: 0.02, crossings: 45 });
  h.ev('ownPitObserver.completions=1; postPitFuel.pendingFor=1; postPitFuel.announcedFor=0; postPitFuel.added_l=80;');
  for (let i = 0; i < 3; i++) { h.ev('maybePostPitFuelUpdate(lastTelemetry)'); await settle(h); }
  const said = finals(h).join('');
  ck('R1 実renderer：残り周回と次の窓の見込みを言う。総不足・再入庫は言わない', /残り約26周/.test(said) && /次のフューエルウインドーは\d+周目の見込み/.test(said) && !/足りない|もう一度入る|この周/.test(said), said);
  ck('R2 同じ給油完了では一度だけ', finals(h).filter(t => /給油完了/.test(t || '')).length === 1, finals(h));
  console.log(`B321 endurance talk: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
