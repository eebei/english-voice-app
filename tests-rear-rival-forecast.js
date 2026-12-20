'use strict';
const assert = require('node:assert/strict');
const pace = require('./desktop/relative-pace');
const rear = require('./desktop/rear-rival-forecast');

const nowMs = 1_700_000_000_000;
const live = {
  race_instance_id: 'test', bridge_process_epoch: 'epoch1', session_num: 2,
  on_track: true, on_pit_road: false, class_pos: 5, lap_dist_pct: 0.4,
  competitors: [{ car_idx: 2, car_number: '3', class_pos: 6,
    on_pit: false, track_surface: 3, progress_delta: 0.03 }],
  gap_authority: { behind: { direction: 'behind', target_car_idx: 2, gap_s: 4, sampled_at: nowMs / 1000 } }
};
let store = pace.emptyStore();
for (const [i, offset] of [110000, 0].entries()) {
  store = pace.observe({ store, now: nowMs - offset, live: { ...live, lap: 10 + i, last: 105,
    lap_valid_clean: true, competitors: [{ ...live.competitors[0], lap: 10 + i, last_lap_s: 104 }] } }).store;
}
const input = { live, store, storeScope: rear.scopeOf(live), liveAgeMs: 0, nowMs, carNumber: '3' };
assert.deepEqual(rear.forecast(input).reaches, [
  { seconds: 3, state: 'estimate', laps: 1, eta_s: 105 },
  { seconds: 1, state: 'estimate', laps: 3, eta_s: 315 }
]);
assert.equal(rear.forecast({ ...input, nowMs: nowMs + 5001 }).reason, 'stale_or_missing_gap');
assert.equal(rear.forecast({ ...input, carNumber: '88' }).reason, 'different_target');
assert.equal(rear.forecast({ ...input, storeScope: 'previous-scoped-store' }).reaches[0].state, 'pace_unavailable');
assert.equal(rear.forecast({ ...input, live: { ...live, competitors: [{ ...live.competitors[0], progress_delta: 1.03 }] } }).reason, 'same_lap_contest_unconfirmed');
assert.equal(rear.forecast({ ...input, live: { ...live, competitors: [{ ...live.competitors[0], on_pit: true }] } }).reason, 'same_lap_contest_unconfirmed');

const preTurnGap = { ...live.gap_authority.behind, gap_s: 2.83, sampled_at: (nowMs - 2000) / 1000 };
const replay = { ...input, store: pace.emptyStore(), live: { ...live, gap_authority: { behind: preTurnGap } } };
assert.equal(rear.forecast({ ...replay, live: { ...replay.live,
  competitors: [{ ...live.competitors[0], progress_delta: undefined }] } }).reason, 'same_lap_contest_unconfirmed');
// Conditional: if live telemetry independently confirms the same-lap scope, 3s needs no pace model.
assert.deepEqual(rear.forecast(replay).reaches.map(item => item.state), ['inside_now', 'pace_unavailable']);
const first = rear.observe({ live: { ...live, lap: 10, last: 105, lap_valid_clean: true,
  competitors: [{ ...live.competitors[0], lap: 10, last_lap_s: 104 }] }, nowMs: nowMs - 1000 });
const reused = rear.observe({ previous: first, live: { ...live, lap: 11, last: 105, lap_valid_clean: true,
  competitors: [{ ...live.competitors[0], car_number: '88', lap: 11, last_lap_s: 110 }] }, nowMs });
assert.equal(reused.store.cars['2'].car_number, '88');
assert.deepEqual(reused.store.cars['2'].samples.map(sample => sample.lap_time_s), [110]);
assert.equal(rear.forecast({ ...input, live: { ...live, lap_dist_pct: 0.01 } }).reason, 'rival_yet_to_cross_line');
assert.equal(rear.forecast({ ...input, live: { ...live, lap_dist_pct: 0.03 } }).reaches[0].state, 'estimate');
const queued = rear.forecast(input);
const newer = { ...live, gap_authority: { behind: { ...live.gap_authority.behind, gap_s: 2.5 } } };
assert.equal(rear.revalidate(queued, { ...input, live: newer }).reaches[0].state, 'inside_now');
assert.equal(rear.revalidate(queued, { ...input, nowMs: nowMs + 5001 }).reason, 'stale_or_missing_gap');
const a = [{ seconds: 3, state: 'estimate', eta_s: 107 }];
assert.equal(rear.deliveryMatches(a, [{ seconds: 3, state: 'estimate', eta_s: 113 }]), true);
assert.equal(rear.deliveryMatches(a, [{ seconds: 3, state: 'estimate', eta_s: 128 }]), false);
assert.equal(rear.deliveryMatches(a, [{ seconds: 3, state: 'inside_now' }]), false);
const lapEstimate = [{ seconds: 3, state: 'estimate', eta_s: 428, laps: 4 }];
assert.equal(rear.deliveryMatches(lapEstimate, [{ seconds: 3, state: 'estimate', eta_s: 464, laps: 4.34 }], 'laps'), true);
assert.equal(rear.deliveryMatches(lapEstimate, [{ seconds: 3, state: 'estimate', eta_s: 535, laps: 5 }], 'laps'), true);
assert.equal(rear.deliveryMatches(lapEstimate, [{ seconds: 3, state: 'estimate', eta_s: 276, laps: 2.58 }], 'laps'), false);
console.log('✅ rear-rival forecast: 20 assertions');
