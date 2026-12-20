(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory(require('./relative-pace'), require('./gap-freshness'));
  } else {
    root.PitwallRearRivalForecast = factory(root.PitwallRelativePace, root.PitwallGapFreshness);
  }
}(globalThis, function (pace, freshness) {
  'use strict';

  const MAX_FORECAST_LAPS = 5;
  const unavailable = reason => ({ available: false, reason });

  function scopeOf(live) {
    if (!live?.race_instance_id || !live.bridge_process_epoch || !Number.isInteger(live.session_num)) return null;
    return JSON.stringify([live.race_instance_id, live.bridge_process_epoch, live.session_num]);
  }

  function observe({ previous, live, nowMs }) {
    const scope = scopeOf(live);
    if (!scope || !Number.isFinite(nowMs)) return { scope: null, store: pace.emptyStore() };
    const prior = previous?.scope === scope ? previous.store : pace.emptyStore();
    const cars = { ...prior.cars };
    const competitors = [];
    for (const car of Array.isArray(live.competitors) ? live.competitors : []) {
      if (!Number.isInteger(car?.car_idx)) continue;
      const entry = cars[String(car.car_idx)];
      if (!car.car_number || (entry && entry.car_number !== car.car_number)) {
        delete cars[String(car.car_idx)];
      } else if (entry) {
        cars[String(car.car_idx)] = { ...entry, samples: [...entry.samples] };
      }
      if (car.car_number) competitors.push(car);
    }
    const self = prior.self ? { ...prior.self, samples: [...prior.self.samples] } : null;
    const { store } = pace.observe({ store: { ...prior, cars, self }, live: { ...live, competitors }, now: nowMs });
    return { scope, store };
  }

  function forecast({ live, store, storeScope, nowMs, liveAgeMs, carNumber }) {
    const scope = scopeOf(live);
    if (!scope) return unavailable('missing_scope');
    const gap = live.gap_authority?.behind;
    const ageMs = nowMs - (gap?.sampled_at ?? Infinity) * 1000;
    if (![nowMs, liveAgeMs, ageMs].every(Number.isFinite)
        || liveAgeMs < 0 || ageMs < 0
        || liveAgeMs > freshness.MAX_AGE_MS || ageMs > freshness.MAX_AGE_MS
        || !gap || gap.direction !== 'behind' || !Number.isInteger(gap.target_car_idx)
        || !Number.isFinite(gap.gap_s) || gap.gap_s <= 0
        || freshness.evaluate(gap, live, nowMs).fate !== freshness.FATE_PLAY) return unavailable('stale_or_missing_gap');

    const target = pace.adjacentTarget(live, 'behind');
    if (!target || target.car_idx !== gap.target_car_idx || !target.car_number
        || (carNumber != null && String(carNumber) !== String(target.car_number))) return unavailable('different_target');
    const car = live.competitors.find(item => item.car_idx === target.car_idx);
    if (car.on_pit !== false || car.track_surface !== 3 || live.on_pit_road !== false || live.on_track !== true
        || !Number.isFinite(car.progress_delta) || car.progress_delta <= 0 || car.progress_delta >= 0.5) {
      return unavailable('same_lap_contest_unconfirmed');
    }

    const pct = live.lap_dist_pct;
    if (!Number.isFinite(pct) || pct < 0 || pct >= 1) return unavailable('line_position_unconfirmed');
    // The Bridge computes the delta from unwrapped CarIdxLap + LapDistPct.
    // If the distance behind exceeds our progress into the lap, the rival
    // has yet to cross the line. Keep the observations but wait for crossing.
    if (car.progress_delta > pct) return unavailable('rival_yet_to_cross_line');

    const comparison = scope === storeScope && store?.cars?.[String(target.car_idx)]?.car_number === target.car_number
      ? pace.compare({ store, live, direction: 'behind', now: nowMs }) : null;
    const reaches = [3, 1].map(seconds => {
      if (gap.gap_s <= seconds) return { seconds, state: 'inside_now' };
      if (!comparison?.available) return { seconds, state: 'pace_unavailable', reason: comparison?.reason ?? 'unverified_sample_scope' };
      if (comparison.verdict !== 'target_faster') return { seconds, state: 'no_reliable_closing_pace' };
      const laps = (gap.gap_s - seconds) / -comparison.delta_s;
      if (laps > MAX_FORECAST_LAPS) return { seconds, state: 'outside_horizon' };
      return { seconds, state: 'estimate', laps, eta_s: laps * comparison.own_median_s };
    });
    return { available: true, scope, target, gap, reaches, comparison };
  }

  function revalidate(candidate, input) {
    if (!candidate?.available) return unavailable('invalid_candidate');
    const current = forecast({ ...input, carNumber: candidate.target.car_number });
    if (current.available && (current.scope !== candidate.scope
        || current.target.car_idx !== candidate.target.car_idx)) return unavailable('forecast_identity_changed');
    return current;
  }

  // Compare in the unit already used to synthesize the audio.
  function deliveryMatches(composed, current, unit = 'seconds') {
    const measure = unit === 'laps' ? 'laps' : 'eta_s';
    const tolerance = unit === 'laps' ? 1 : 10;
    return composed.length === current.length && composed.every((reach, i) => {
      const updated = current[i];
      return reach.seconds === updated.seconds && reach.state === updated.state
        && (reach.state !== 'estimate' || (Math.abs(reach[measure] - updated[measure]) <= tolerance
          && (!reach.eta_range || (updated.eta_s >= reach.eta_range[0] && updated.eta_s <= reach.eta_range[1]))));
    });
  }

  return { MAX_FORECAST_LAPS, scopeOf, observe, forecast, revalidate, deliveryMatches };
}));
