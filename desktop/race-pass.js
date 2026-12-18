'use strict';

(function (root) {
  function create() {
    const rivals = new Map();
    let scope = null;
    let last = null;
    let targetArmed = false;

    function update(live, now) {
      const nextScope = live?.race_instance_id && JSON.stringify([live.race_instance_id, live.session_num, live.bridge_process_epoch, live.cust_id]);
      if (nextScope !== scope || !last || now <= last.at || now - last.at > 1500) {
        rivals.clear();
        last = null;
        targetArmed = false;
        scope = nextScope;
      }
      if (!scope || live.session_type !== 'Race' || live.lifecycle_state !== 'RACING'
          || live.on_track !== true || live.on_pit_road !== false
          || live.player_track_surface !== 3 || !Number.isInteger(live.lap)) {
        rivals.clear();
        last = null;
        targetArmed = false;
        return [];
      }

      const cars = (Array.isArray(live.competitors) ? live.competitors : []).filter(car =>
        Number.isInteger(car.car_idx) && car.on_pit === false && car.track_surface === 3
        && Number.isFinite(car.rel_gap_s) && Number.isFinite(car.progress_delta)
        && Math.abs(car.progress_delta) < 0.5 && Math.abs(car.rel_gap_s) <= 12);
      const present = new Set(cars.map(car => car.car_idx));
      for (const idx of rivals.keys()) if (!present.has(idx)) rivals.delete(idx);

      const events = [];
      for (const car of cars) {
        const behind = car.rel_gap_s > 0 && car.progress_delta > 0;
        const ahead = car.rel_gap_s < 0 && car.progress_delta < 0;
        if (!behind && !ahead) continue;
        const prior = rivals.get(car.car_idx);
        const close = Math.abs(car.rel_gap_s) <= 2;
        let pass = prior?.pass;
        if (prior && now - prior.at > 1500) pass = null;
        if (ahead) {
          if (pass && !pass.called && now - pass.at <= 5000 && close && Number.isInteger(live.incidents)
              && Number.isInteger(pass.incidents) && live.incidents > pass.incidents) {
            events.push({ kind: 'retake', car, scope });
          }
          pass = null;
        } else if (prior?.ahead && now - prior.at <= 1500 && prior.close && close) {
          pass = { at: now, incidents: live.incidents, clearSince: null, called: false };
        }
        if (behind && pass && !pass.called) {
          pass.clearSince = car.rel_gap_s >= 0.3 ? (pass.clearSince ?? now) : null;
          if (pass.clearSince !== null && now - pass.clearSince >= 5000) {
            events.push({ kind: 'pass', car, scope });
            pass.called = true;
            targetArmed = true;
          }
        }
        rivals.set(car.car_idx, { ahead, behind, close, pass, at: now });
      }

      const target = cars.find(car => car.class_pos === live.class_pos - 1
        && car.rel_gap_s < 0 && car.progress_delta < 0 && car.car_number && car.name);
      if (targetArmed && last && live.lap === last.lap + 1) {
        if (target) events.push({ kind: 'target', car: target, seconds: Math.ceil(-target.rel_gap_s), scope, lap: live.lap });
        targetArmed = false;
      }
      last = { at: now, lap: live.lap, target };
      return events;
    }

    function current(event) {
      if (!last || scope !== event.scope) return false;
      if (event.kind === 'target') {
        return last.lap === event.lap && last.target?.car_idx === event.car.car_idx
          && Math.ceil(-last.target.rel_gap_s) === event.seconds;
      }
      const state = rivals.get(event.car.car_idx);
      return event.kind === 'pass' ? state?.behind === true && state.pass?.called === true : state?.ahead === true;
    }

    return { update, current };
  }

  const api = { create };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.PitwallRacePass = api;
}(typeof globalThis === 'object' ? globalThis : this));
