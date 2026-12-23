(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.PitwallPaceEvidence = api;
}(globalThis, function () {
  'use strict';

  const unavailable = reason => ({ available: false, reason });
  const positive = value => Number.isFinite(value) && value > 0;
  const median = values => values.slice().sort((a, b) => a - b)[1];

  // Samples must be matched by completed lap and by a shared observation point.
  function paceForecast({ direction, rows, current, remainingLaps, nowMs, reach = direction === 'ahead' ? 0.5 : 3 }) {
    if (!['ahead', 'behind'].includes(direction) || !current?.scope || !current.carNumber
        || !Number.isInteger(current.carIdx) || current.sameClass !== true || current.sameLap !== true
        || current.ownOnTrack !== true || current.rivalOnTrack !== true
        || current.ownOnPit !== false || current.rivalOnPit !== false
        || !Number.isInteger(current.positionOffset)
        || (direction === 'behind' ? current.positionOffset < 1 || current.positionOffset > 3 : current.positionOffset >= 0)) {
      return unavailable('target_identity_or_position_unconfirmed');
    }
    if (![0.5, 1, 3].includes(reach) || (direction === 'ahead' && reach !== 0.5)
        || !positive(current.gapS) || !current.gapSource || !Number.isFinite(nowMs)
        || !Number.isFinite(current.at) || nowMs-current.at < 0 || nowMs-current.at > 5000) {
      return unavailable('stale_or_missing_gap');
    }
    if (current.gapS <= reach) return { available:true, state:'inside_now', reach };
    const samples = Array.isArray(rows) ? rows.slice(-3) : [];
    if (samples.length !== 3 || !samples[0]?.pointId || !samples.every((row, i) =>
      row.scope === current.scope && row.carNumber === current.carNumber && row.carIdx === current.carIdx
      && row.direction === direction && row.pointId === samples[0].pointId && row.gapSource === current.gapSource
      && row.comparable === true && Number.isInteger(row.lap) && row.lap > 0
      && positive(row.ownLapS) && positive(row.rivalLapS) && positive(row.gapS)
      && Number.isFinite(row.at) && current.at >= row.at
      && (i === 0 || (row.lap === samples[i-1].lap+1
        && Math.abs((row.at-samples[i-1].at)/1000-row.ownLapS) <= Math.max(4,row.ownLapS*0.12))))) {
      return unavailable('three_comparable_paired_laps_required');
    }
    const lapPeriod = median(samples.map(row => row.ownLapS));
    if (nowMs-samples[2].at > (lapPeriod+4)*1000) return unavailable('stale_anchor_lap');
    const gains = samples.map(row => direction === 'behind' ? row.ownLapS-row.rivalLapS : row.rivalLapS-row.ownLapS);
    const gain = median(gains);
    const conservativeGain = median(gains.map((gain, i) => gain-(samples[i].rivalLapUncertaintyS ?? 0)));
    const first = samples[0].gapS;
    const prior = samples[1].gapS;
    const latest = samples[2].gapS;
    const shrink = first-latest;
    if (conservativeGain < 0.5 || shrink < 1 || latest >= prior || current.widening === true || current.gapS-latest > 0.5) {
      return { ...unavailable('pace_and_gap_do_not_confirm_closing'), gain, shrink, latest, currentGapS:current.gapS };
    }
    const closingPerLap = Math.min(conservativeGain, shrink/2);
    const evidence = { scope:current.scope, carIdx:current.carIdx, carNumber:current.carNumber,
      gapSource:current.gapSource, currentGapS:current.gapS, observedAt:current.at, samples, gain, conservativeGain, shrink, closingPerLap };
    const laps = (current.gapS-reach)/closingPerLap;
    const beyondFinish = positive(remainingLaps) && laps > remainingLaps;
    if (laps > 5) return { available:true, state:'outside_horizon', reach, beyondFinish, evidence };
    if (beyondFinish) return { available:true, state:'beyond_finish', reach, evidence };
    if (!positive(remainingLaps)) return unavailable('remaining_laps_unconfirmed');
    return { available:true, state:'estimate', reach, laps, etaS:laps*lapPeriod, evidence };
  }

  const gapSource = 'physical_traffic_gap';

  function currentTarget(live, car, direction, at, scope) {
    const pct = live.lap_dist_pct;
    const signed = car.rel_gap_s;
    const distance = car.progress_delta;
    return {
      scope, at, gapSource, carIdx:car.car_idx, carNumber:car.car_number,
      sameClass:true, sameLap:Number.isInteger(live.pace_anchor?.own_completed_lap)
        && car.pace_completed_lap === live.pace_anchor.own_completed_lap
        && Number.isFinite(pct) && Number.isFinite(distance) && Math.abs(distance)<0.5
        && (direction==='behind' ? distance>0 && distance<=pct : distance<0 && pct-distance<1),
      ownOnTrack:live.on_track, rivalOnTrack:car.track_surface===3,
      ownOnPit:live.on_pit_road, rivalOnPit:car.on_pit,
      positionOffset:car.class_pos-live.class_pos,
      gapS:direction==='behind' ? signed : -signed
    };
  }

  function pushAdvice({ forecast, rearClear, tyresReady }) {
    return forecast?.available === true && forecast.state === 'estimate' && forecast.reach === 0.5
      && rearClear === true && tyresReady === true && forecast.evidence.samples[0].direction === 'ahead';
  }

  function tyreAdvice({ baseline, recent, relevant, measurement }) {
    if (relevant !== true) return unavailable('no_position_or_pit_decision');
    if (!Array.isArray(baseline) || !Array.isArray(recent) || baseline.length !== 3 || recent.length !== 3
        || !baseline[0]?.conditionKey || !baseline[0]?.stintKey) return unavailable('three_comparable_laps_required');
    const rows = [...baseline, ...recent];
    if (!rows.every((row, i) => row.valid === true && row.conditionKey === rows[0].conditionKey
        && row.stintKey === rows[0].stintKey && positive(row.lapS) && Number.isInteger(row.lap)
        && (i === 0 || row.lap > rows[i-1].lap) && (i < 4 || row.lap === rows[i-1].lap + 1))) {
      return unavailable('conditions_or_completed_laps_unconfirmed');
    }
    const lossS = median(recent.map(row=>row.lapS))-median(baseline.map(row=>row.lapS));
    if (lossS+1e-9 < 0.6) return unavailable('pace_loss_below_threshold');
    const checkedTemperature = measurement?.available === true && measurement.source === 'in_run'
      && measurement.stintKey === rows[0].stintKey && measurement.conditionKey === rows[0].conditionKey
      && measurement.lap === recent[2].lap && measurement.calibrated === true && Boolean(measurement.channel)
      && Number.isFinite(measurement.celsius);
    return { available:true, lossS, cause:'unconfirmed', temperature:checkedTemperature ? measurement.celsius : null,
      baselineLaps:baseline.map(row=>row.lap), recentLaps:recent.map(row=>row.lap),
      trial:'reduce_sliding', checkAfterLaps:2 };
  }

  return { paceForecast, pushAdvice, tyreAdvice, currentTarget };
}));
