#!/usr/bin/env python3
"""R-B314-4: after a refuel, no automatic further stop Plan while saving reaches the finish.

Real poll replay (replay_harness) of the synthetic Road Atlanta early stop (L15): only the
litres added differ. Decision/BOX output is read from the real loop, never injected.
R-B314-6: the `ContinuousLapRace` / `ContinuousTimedRace` replays burn fuel inside every lap
(the older step fixture keeps it constant for a whole lap, which hid a one-lap undercount).
Field reference (11/25 20:26:38): 46.147 L, 3.807 L/lap, 12 crossings -> a "set 1 L" Plan was
committed and spoken.
"""
import asyncio
import json
import math
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import bridge  # noqa: E402
import final_lap  # noqa: E402
import driver_pit_event  # noqa: E402,F401
import fuel_strategy as fs  # noqa: E402
import tests_wo019_post_stop_plan as post_stop  # noqa: E402

# Step fixture (it drives lap 15 again after the stop): held right after the stop, released later.
LATE_RELEASE_ADD = 9.0
# Continuous replays (finish fuel: lap race `add - 9.6`).
LAP_REACHABLE_ADD = 9.8
# Timed 2640/+0.2: 10.0 L ends 0.4 L above empty on the real count, short only against the upper lap.
TIMED_REACHABLE_ADD = 10.0


class Verdict(unittest.TestCase):
    def test_field_values_do_not_need_another_stop(self):
        self.assertIs(fs.repeat_stop_not_required(46.147, 3.807, 12, None, 0.05), True)
        self.assertIs(fs.repeat_stop_not_required(46.147, 3.807, 12, None, None), True)

    def test_upper_count_uses_the_same_save_limit(self):
        self.assertIs(fs.repeat_stop_not_required(40.0, 3.8, 10, 11, 0.023), True)
        self.assertIs(fs.repeat_stop_not_required(38.0, 3.8, 10, None, 0.023), True)
        self.assertIs(fs.repeat_stop_not_required(38.0, 3.8, 10, 11, 0.023), False)
        self.assertIs(fs.repeat_stop_not_required(20.0, 3.8, 12, None, 0.1), False)

    def test_unknown_values(self):
        for args in ((None, 3.8, 10), (40, None, 10), (40, 0, 10), (40, 3.8, None), (40, 3.8, 0)):
            self.assertIsNone(fs.repeat_stop_not_required(*args))

    def test_same_limit_as_desktop(self):
        with open(os.path.join(HERE, '..', 'desktop', 'fuel-finish.js'), encoding='utf-8') as f:
            js = f.read()
        self.assertEqual(float(re.search(r'SAVE_MAX_RATIO = ([0-9.]+)', js).group(1)), fs.SAVE_MAX_RATIO)


class _Event:
    def __init__(self, added):
        self.service = type('S', (), {'fuel_added_l': added})()


class Hold(unittest.TestCase):
    def hold(self, **kw):
        args = dict(pit_events_store={'a': _Event(36.9)}, requirement=None, race_instance_id='sub:1',
                    session_num=2, fuel_level_l=46.147, avg_fuel_per_lap_l=3.807, crossings=12,
                    crossings_upper=None, lap_dist_pct=0.05, multi_stop=False)
        args.update(kw)
        return bridge.hold_repeat_fuel_stop(**args)

    def test_conditions(self):
        self.assertIs(self.hold(), True)
        self.assertIs(self.hold(pit_events_store={}), False)
        self.assertIs(self.hold(pit_events_store={'a': _Event(0.0)}), False, 'a 0 L visit is no refuel')
        self.assertIs(self.hold(multi_stop=True), False)
        self.assertEqual(self.hold(fuel_level_l=20.0), 'short')
        self.assertIsNone(self.hold(avg_fuel_per_lap_l=None))

    def test_required_refuels_apply_only_to_the_same_race(self):
        need2 = {'race_instance_id': 'sub:1', 'session_num': 2, 'refuels_required': 2}
        self.assertIs(self.hold(requirement=need2), False)
        self.assertIs(self.hold(requirement=need2, pit_events_store={'a': _Event(30), 'b': _Event(5)}), True)
        self.assertIs(self.hold(requirement=dict(need2, race_instance_id='sub:9')), True)
        self.assertIs(self.hold(requirement=dict(need2, session_num=1)), True)
        self.assertIs(self.hold(requirement=dict(need2, refuels_required=None)), True)

    def test_command_validation(self):
        before = bridge._driver_refuel_requirement
        try:
            self.assertTrue(bridge._set_driver_refuel_requirement(
                {'race_instance_id': 'sub:1', 'session_num': 2, 'refuels_required': 2}))
            self.assertEqual(bridge._driver_refuel_requirement['refuels_required'], 2)
            for bad in ('2', True, -1, 99, 1.5):
                self.assertFalse(bridge._set_driver_refuel_requirement({'refuels_required': bad}))
            self.assertEqual(bridge._driver_refuel_requirement['refuels_required'], 2)
        finally:
            bridge._driver_refuel_requirement = before


class Command(unittest.TestCase):
    def test_websocket_command_reaches_the_requirement(self):
        class Socket:
            def __init__(self):
                self.messages = [json.dumps({'cmd': 'refuel_requirement', 'refuels_required': 2,
                                             'race_instance_id': 'sub:1', 'session_num': 2})]

            def __aiter__(self):
                return self

            async def __anext__(self):
                if not self.messages:
                    raise StopAsyncIteration
                return self.messages.pop(0)

            async def send(self, data):
                pass

        before = bridge._driver_refuel_requirement
        try:
            bridge._driver_refuel_requirement = None
            asyncio.run(bridge.handler(Socket()))
            self.assertEqual(bridge._driver_refuel_requirement,
                             {'race_instance_id': 'sub:1', 'session_num': 2, 'refuels_required': 2})
        finally:
            bridge._driver_refuel_requirement = before


class Gate(unittest.TestCase):
    def run_gate(self, frames):
        gate, out = (False, None), []
        for verdict, t in frames:
            gate, block, event = bridge.step_repeat_stop_gate(gate, verdict, t)
            out.append((block, event))
        return out

    def test_one_short_frame_does_not_release_a_hold(self):
        self.assertEqual(self.run_gate([(True, 0), ('short', 10), (True, 10.1), ('short', 20), ('short', 21.9)]),
                         [(True, 'held'), (True, None), (True, None), (True, None), (True, None)])

    def test_sustained_shortage_releases_once_and_blocks_that_frame_for_recalculation(self):
        self.assertEqual(self.run_gate([(True, 0), ('short', 10), ('short', 12), ('short', 12.1)]),
                         [(True, 'held'), (True, None), (True, 'released'), (False, None)])

    def test_never_held_shortage_is_not_delayed(self):
        self.assertEqual(self.run_gate([('short', 5), ('short', 7)]), [(False, None), (False, None)])

    def test_unknown_keeps_a_hold_and_starts_none(self):
        self.assertEqual(self.run_gate([(None, 0)]), [(False, None)])
        self.assertEqual(self.run_gate([(True, 0), (None, 1)]), [(True, 'held'), (True, None)])

    def test_rule_not_applicable_releases_at_once(self):
        self.assertEqual(self.run_gate([(True, 0), (False, 0.1)]), [(True, 'held'), (True, 'released')])
        self.assertEqual(self.run_gate([(False, 0)]), [(False, None)])


class Replay(unittest.TestCase):
    def test_hold_released_when_saving_no_longer_reaches_plans_from_a_fresh_recalculation(self):
        # saving covers it right after the stop; later the per-lap shortage grows past it.
        r = post_stop.run(LATE_RELEASE_ADD)
        self.assertTrue(r.logs_containing('REPEAT STOP HELD:'))
        self.assertTrue(r.logs_containing('REPEAT STOP RELEASED'))
        plans = post_stop.post(r)
        self.assertEqual(len(plans), 1)
        self.assertGreater(plans[0]['options_snapshot']['current_lap'], 15,
                           'rebuilt from a later frame, not the snapshot taken at the stop')
        self.assertEqual([b['decision_id'] for b in r.by_trigger('strategy_plan_box_call')],
                         [plans[0]['decision_id']])

    def test_unreachable_shortage_still_gets_a_plan_and_box(self):
        r = post_stop.run(2.0)
        self.assertEqual(r.logs_containing('REPEAT STOP HELD:'), [])
        self.assertEqual(len(post_stop.post(r)), 1)
        self.assertEqual(len(r.by_trigger('strategy_plan_box_call')), 1)

class Crossings(unittest.TestCase):
    """The shared finish contract (final_lap.py): own S/F crossings still to be made, running lap included."""

    def lap(self, **kw):
        args = dict(total_laps=25, current_lap=20, own_lap_dist_pct=0.5, own_pace_s=110.0,
                    leader_lap=22, leader_lap_dist_pct=0.6, leader_pace_s=100.0,
                    is_driver_overall_leader=False)
        args.update(kw)
        return final_lap.evaluate_lap_race_finish(**args)

    def test_lapped_car_finishes_at_its_first_crossing_after_the_leader(self):
        # leader needs (25-22+1-0.6)=3.4 laps = 340 s; own crossings at 55/165/275/385 s -> the 4th ends it.
        r = self.lap()
        self.assertEqual((r['crossings'], r['crossings_upper'], r['basis']),
                         (4, 4, final_lap.BASIS_LEADER_LIMITED))

    def test_everything_unproven_keeps_the_full_distance(self):
        for kw in (dict(is_driver_overall_leader=True), dict(is_driver_overall_leader=None),
                   dict(leader_lap=20, leader_lap_dist_pct=0.9), dict(leader_pace_s=None),
                   dict(leader_lap_dist_pct=None), dict(own_pace_s=None)):
            with self.subTest(kw=kw):
                r = self.lap(**kw)
                self.assertEqual((r['crossings'], r['basis']), (6, final_lap.BASIS_LAPS_TOTAL))
        self.assertEqual(self.lap(leader_lap=26)['crossings'], 1, 'the leader has finished: next crossing ends it')
        self.assertIsNone(self.lap(current_lap=26))
        self.assertIsNone(self.lap(total_laps=0))

    def test_counts_move_with_the_lap_counter(self):
        now = final_lap.lap_race_crossings_now
        self.assertEqual(now(None, 16, 25), (10, 10))
        self.assertEqual(now(None, 25, 25), (1, 1))
        self.assertEqual(now(self.lap(), 21, 25), (3, 3))
        self.assertEqual(now(self.lap(), 24, 25), (1, 1))
        self.assertEqual(now(self.lap(), 21, 30), (10, 10), 'another race distance: not reused')
        self.assertEqual(now(None, None, 25), (None, None))

    def timed(self, **kw):
        args = dict(is_time_race=True, lap_crossings=(None, None), current_lap=16,
                    fuel_strategy={'estimated_crossings_to_finish': 11, 'evaluated_lap': 15},
                    timed_evaluation={'crossings_upper': 12, 'evaluated_lap': 15})
        args.update(kw)
        return bridge.repeat_stop_crossings(**args)

    def test_timed_race_removes_laps_started_since_each_evaluation(self):
        self.assertEqual(self.timed(current_lap=15), (11, 12))
        self.assertEqual(self.timed(), (10, 11))
        self.assertEqual(self.timed(current_lap=40), (None, None))
        self.assertEqual(self.timed(fuel_strategy={'estimated_crossings_to_finish': 10, 'evaluated_lap': 16}),
                         (10, 11), 'central re-evaluated mid-lap, upper still from lap 15')
        self.assertEqual(self.timed(fuel_strategy={'provisional_laps_to_time_expiry': 8, 'evaluated_lap': 16}),
                         (7, 8), 'the provisional count already holds one possible final lap: it is the upper one')
        self.assertEqual(self.timed(fuel_strategy={'provisional_laps_to_time_expiry': 1, 'evaluated_lap': 16}),
                         (1, 1))
        self.assertEqual(bridge.repeat_stop_crossings(
            is_time_race=False, lap_crossings=(6, 6), fuel_strategy=None, timed_evaluation=None,
            current_lap=20), (6, 6))

    def test_upper_forecast_does_not_count_one_uncertainty_twice(self):
        # leader forecast 750 s, 5.7 s after time zero, 2 % clock margin, 107 s leader laps.
        upper = final_lap._upper_crossings(106.5, 108.0, 750.4, 107.0, 744.8)
        central = final_lap._driver_crossings(106.5, 108.0, 750.4)
        self.assertEqual((central, upper), (7, 8))

    def test_reserve_is_the_larger_of_the_two_never_the_sum(self):
        self.assertEqual(fs.stop_reserve_l(2.9, 10, 10), 0.5)
        self.assertEqual(fs.stop_reserve_l(2.9, 10, 11), 2.9)
        self.assertEqual(fs.stop_reserve_l(2.9, 10, None), 0.5)
        self.assertEqual(fs.stop_reserve_l(None, 10, 11), 0.5)

    def test_box_authority_accepts_a_lapped_finish(self):
        total, reserve = bridge.finish_authority_geometry(25, 20, 4, 4, 2.9)
        self.assertEqual((total, reserve), (23, 0.5))
        self.assertEqual(bridge.finish_authority_geometry(25, 20, 6, 6, 2.9), (25, 0.5))
        inputs = post_stop.fta.build_inputs(
            race_instance_id='sub:1', session_num=0, source_frame_sequence=1, session_time_s=1.0,
            current_lap=20, total_laps=total, lap_dist_pct=0.5, fuel_level_l=7.0, avg_fuel_per_lap_l=2.9,
            clean_laps_sampled=5, effective_capacity_l=60.0, driver_pit_sequence=1, is_lap_race=True,
            reserve_l=reserve)
        check = post_stop.fta.evaluate(inputs, 21)
        self.assertTrue(check['available'], check)
        self.assertAlmostEqual(check['total_need_l'], 2.9 * (4 - 0.5) + 0.5)

    def test_stop_plan_target_is_reachable_and_never_the_final_lap(self):
        def plans(**kw):
            args = dict(snapshot_id='x', current_lap=20, fuel_level_l=7.0, avg_fuel_per_lap_l=2.9,
                        clean_laps_sampled=5, crossings_to_finish=6, effective_capacity_l=60.0,
                        lap_dist_pct=0.5)
            args.update(kw)
            return post_stop.so.build_initial_plans(**args)
        r = plans()
        # 7.0 L: end of lap 21 is reachable with reserve (7.0 - 2.9*1.5 = 2.65), end of 22 is not.
        self.assertEqual(r['plan_a']['target_lap'], 21)
        self.assertAlmostEqual(r['plan_a']['add_fuel_l'], 2.9 * 5.5 + 0.5 - 7.0, places=3)
        self.assertEqual(plans(fuel_level_l=12.0)['plan_a']['target_lap'], 23)
        # upper forecast one lap further: no stop for it alone, but a needed stop covers it once.
        self.assertEqual(plans(fuel_level_l=17.0, amount_reserve_l=2.9)['plan_a']['action'], 'stay_out')
        self.assertAlmostEqual(plans(amount_reserve_l=2.9)['plan_a']['add_fuel_l'],
                               2.9 * 5.5 + 2.9 - 7.0, places=3)
        self.assertEqual(plans(fuel_level_l=16.0, crossings_to_finish=6)['plan_a']['target_lap'], 24,
                         'the final lap is 25')
        last = plans(current_lap=25, crossings_to_finish=1, fuel_level_l=0.5)
        self.assertEqual((last['reason'], last['plan_a']['action']), ('final_lap_no_stop', 'stay_out'))

    def test_capacity_check_does_not_count_the_target_lap_after_the_stop(self):
        # R-B314-16: 60 L, 3.3 L/lap, 36 crossings, 5 % into lap 1. The stop is at the end of lap 18,
        # so 18 laps remain after it: 3.3 x 18 + 0.5 = 59.9 L. Counting lap 18 again gave 63.2 L.
        def plan_a(**kw):
            args = dict(snapshot_id='x', current_lap=1, fuel_level_l=60.0 - 3.3 * 0.05, avg_fuel_per_lap_l=3.3,
                        clean_laps_sampled=5, crossings_to_finish=36, effective_capacity_l=60.0,
                        lap_dist_pct=0.05)
            args.update(kw)
            return post_stop.so.build_initial_plans(**args)['plan_a']
        fits = plan_a()
        self.assertEqual((fits['available'], fits['target_lap'], fits['set_fuel_l'],
                          fits['remaining_crossings_after_stop']), (True, 18, 60, 18))
        self.assertAlmostEqual(fits['fuel_at_stop_l'] + fits['add_fuel_l'], 59.9, places=3)
        # Really too much for one stop: 0.1 L less tank, or the upper-forecast distance on top.
        for kw in (dict(effective_capacity_l=59.8), dict(amount_reserve_l=2.0), dict(crossings_to_finish=37)):
            over = plan_a(**kw)
            self.assertEqual((over['available'], over['reason']), (False, 'effective_capacity_insufficient'), kw)
        # Without a lap position the older count (stop at the start of the target lap) is unchanged.
        # (60.0 L at a lap start reaches the start of lap 19 with the reserve: 18 laps remain there.)
        unknown = dict(lap_dist_pct=None, fuel_level_l=60.0)
        self.assertEqual(plan_a(**unknown)['target_lap'], 19)
        self.assertTrue(plan_a(**unknown)['available'])
        self.assertFalse(plan_a(effective_capacity_l=59.8, **unknown)['available'])
        # Two stops needed (41 laps x 2.9): on lap 21 with 2.0 L the pit entry is out of reach even
        # with the reserve, so no confirmed stop is made there. With 3.0 L it is reached on the reserve.
        late = dict(current_lap=21, avg_fuel_per_lap_l=2.9, crossings_to_finish=21)
        short = plan_a(fuel_level_l=2.0 - 2.9 * 0.05, **late)
        self.assertEqual((short['available'], short['reason'], short['target_lap']),
                         (False, 'effective_capacity_insufficient', 21))
        on_reserve = plan_a(fuel_level_l=3.0 - 2.9 * 0.05, **late)
        self.assertEqual((on_reserve['available'], on_reserve['target_lap']), (True, 21))
        # The fuel-save extension (Plan C) assumes the saving that reaches that lap.
        plan_c = post_stop.so.build_initial_plans(
            snapshot_id='x', current_lap=1, fuel_level_l=60.0 - 2.9 * 0.05, avg_fuel_per_lap_l=2.9,
            clean_laps_sampled=5, crossings_to_finish=41, effective_capacity_l=60.0,
            lap_dist_pct=0.05)['plan_c']
        self.assertEqual((plan_c['fuel_feasible'], plan_c['target_lap']), (True, 21))

    def test_pit_window_reach_counts_the_target_lap(self):
        # 3 laps to the target, 2.9 L/lap, 20 % done: the end of the target lap needs 2.9 x 3.8 = 11.02 L
        # plus 0.5 L reserve; 10.0 L reaches only the start of it.
        import plan_fuel_authority as pfa
        options = {'available': True, 'selected_plan': 'A', 'plan_a': {
            'available': True, 'target_lap': 23, 'add_fuel_l': 5.0, 'fuel_at_stop_l': 1.0,
            'remaining_crossings_after_stop': 2}}
        args = dict(current_lap=20, avg_fuel_per_lap_l=2.9, effective_capacity_l=60.0, lap_dist_pct=0.2)
        low = pfa.evaluate({'band': 'critical'}, options, fuel_level_l=10.0, **args)
        self.assertEqual((low['allow_p0_pit_now'], low['override_reason']),
                         (True, 'cannot_reach_selected_pit_window'))
        high = pfa.evaluate({'band': 'critical'}, options, fuel_level_l=11.6, **args)
        self.assertNotEqual(high['override_reason'], 'cannot_reach_selected_pit_window')

    def test_refuel_count(self):
        self.assertEqual(bridge.count_refuels({'a': _Event(30), 'b': _Event(0.0), 'c': _Event(0.5)}), 2)
        self.assertEqual(bridge.count_refuels(None), 0)


PER_LAP_FRAMES = 10
ROAD = post_stop.road
BURN = ROAD.FUEL_PER_LAP
_CONTINUOUS = {}


def _lap_time(lap):
    return ROAD.LAP_S + (lap - 1) * 0.01 if lap >= 1 else 0.0


def continuous_frames(frame, first, final, fuel):
    """Laps first..final with fuel falling inside each lap; `frame(lap, pct, fuel, last_time, line)`."""
    out = []
    for lap in range(first, final + 1):
        for i in range(PER_LAP_FRAMES):
            pct = (i + 0.5) / PER_LAP_FRAMES
            out.append(frame(lap, pct, max(0.0, fuel - BURN * pct), _lap_time(lap - 1), False))
        fuel -= BURN
        out.append(frame(lap + 1, 0.01, max(0.0, fuel - BURN * 0.01), _lap_time(lap), True))
    return out


def lap_race(add, gate=True):
    """25-lap race, 2.9 L/lap, one stop on lap 15 adding `add` litres."""
    def frame(lap, pct, fuel, last, line, **kw):
        frame.t += 1.0
        return post_stop.rh.make_frame(
            SessionTime=frame.t, Lap=lap, LapDistPct=pct, FuelLevel=fuel, LapLastLapTime=last,
            SessionLapsRemain=ROAD.LAPS_TOTAL - lap, SessionLapsTotal=ROAD.LAPS_TOTAL, **kw)
    frame.t = 100.0
    out = continuous_frames(frame, 1, 14, 60.0)
    at_pit = 60.0 - BURN * 14
    visit, fuel, t, _ = ROAD.pit_visit(lap=15, fuel_before=at_pit, fuel_added=add, start_time=frame.t + 1.0)
    frame.t = t
    out += visit + [frame(16, 0.01, fuel - BURN * 0.01, _lap_time(14), True)]
    out += continuous_frames(frame, 16, ROAD.LAPS_TOTAL, fuel)
    return _replay(('lap', add, gate), out, ROAD.ROAD_ATLANTA_SESSION_INFO, gate)


def timed_race(add, duration, leader_offset, gate=True):
    """Timed race: 108 s laps, the overall leader (107 s) `leader_offset` laps ahead at the start."""
    info = ROAD.ROAD_ATLANTA_SESSION_INFO.replace(
        'SessionLaps: %d' % ROAD.LAPS_TOTAL, 'SessionLaps: unlimited').replace(
        'SessionTime: unlimited', 'SessionTime: %.4f sec' % duration)
    leader = 107.0

    def frame(lap, pct, fuel, last, line, **kw):
        t = 100.0 + (lap - 1 + pct) * ROAD.LAP_S
        position = (t - 100.0) / leader + leader_offset
        leader_lap = int(position) + 1
        return post_stop.rh.make_frame(
            SessionTime=t, Lap=lap, LapDistPct=pct, FuelLevel=fuel, LapLastLapTime=last,
            SessionTimeRemain=max(0.0, duration - (t - 100.0)), SessionLapsTotal=32767,
            SessionLapsRemain=32767, CarIdxLapDistPct=[pct, position % 1.0, 0.05],
            CarIdxLap=[lap, leader_lap, lap],
            CarIdxLastLapTime=[108.0, leader + (leader_lap % 5) * 0.01, 109.0], **kw)

    crossing = 1
    while crossing * leader - leader_offset * leader < duration:
        crossing += 1
    driver_laps = 1
    while driver_laps * ROAD.LAP_S < crossing * leader - leader_offset * leader:
        driver_laps += 1
    out = continuous_frames(frame, 1, 14, 60.0)
    fuel = 60.0 - BURN * 14
    for i in range(7):
        pit = frame(15, 0.95 + i * 0.001, fuel, _lap_time(14), False, OnPitRoad=True,
                    Speed=18.0 if i < 2 else 0.0)
        out.append(pit)
    fuel += add
    out.append(frame(15, 0.99, fuel, _lap_time(14), False, Speed=22.0))
    out.append(frame(16, 0.01, fuel - BURN * 0.01, _lap_time(14), True))
    out += continuous_frames(frame, 16, driver_laps, fuel)
    r = _replay(('timed', add, duration, leader_offset, gate), out, info, gate)
    return r, driver_laps


def _replay(key, frames, info, gate):
    if key not in _CONTINUOUS:
        original = bridge.hold_repeat_fuel_stop
        if not gate:
            bridge.hold_repeat_fuel_stop = lambda **kw: False
        try:
            _CONTINUOUS[key] = post_stop.rh.replay(frames, session_info=info)
        finally:
            bridge.hold_repeat_fuel_stop = original
    return _CONTINUOUS[key]


class ContinuousLapRace(unittest.TestCase):
    def assert_plan_and_reachable_box(self, r):
        plans = post_stop.post(r)
        self.assertEqual(len(plans), 1)
        boxes = r.by_trigger('strategy_plan_box_call')
        self.assertEqual([b['decision_id'] for b in boxes], [plans[0]['decision_id']])
        proof = boxes[0]['authority_proof']
        inputs, check = proof['fuel_inputs'], proof['validation']
        self.assertGreaterEqual(check['entry_fuel_lower_bound_l'], inputs['reserve_l'], 'the pits are reachable')
        self.assertGreaterEqual(
            inputs['fuel_level_l'] + proof['set_fuel_l'],
            inputs['avg_fuel_per_lap_l'] * (inputs['crossings_to_finish'] - inputs['lap_dist_pct']),
            'the amount reaches the flag')
        return plans[0]

    def test_unreachable_shortage_is_planned_right_after_the_stop(self):
        # without saving these end 2.1 .. 3.6 L short; f9a6af3 held 7.5/7.0 to the end.
        for add in (7.5, 7.0, 6.5, 6.0):
            with self.subTest(add=add):
                r = lap_race(add)
                self.assertEqual(r.logs_containing('REPEAT STOP HELD:'), [])
                plan = self.assert_plan_and_reachable_box(r)
                self.assertEqual(plan['options_snapshot']['current_lap'], 16)

    def test_reachable_shortage_is_held(self):
        r = lap_race(LAP_REACHABLE_ADD)
        self.assertTrue(r.logs_containing('REPEAT STOP HELD:'))
        self.assertEqual(r.logs_containing('REPEAT STOP RELEASED'), [])
        self.assertEqual(post_stop.post(r), [])
        self.assertEqual(r.by_trigger('strategy_plan_box_call'), [])

    def test_premise_the_held_stop_would_be_planned_without_the_gate(self):
        r = lap_race(LAP_REACHABLE_ADD, gate=False)
        self.assertEqual(len(post_stop.post(r)), 1)

    def test_shortage_that_outgrows_saving_is_planned_while_the_pits_are_reachable(self):
        r = lap_race(8.0)
        self.assertTrue(r.logs_containing('REPEAT STOP HELD:'))
        self.assertTrue(r.logs_containing('REPEAT STOP RELEASED'))
        plan = self.assert_plan_and_reachable_box(r)
        self.assertGreater(plan['options_snapshot']['current_lap'], 16)

    def test_an_unmet_required_refuel_is_not_held(self):
        before = bridge._driver_refuel_requirement
        try:
            bridge._driver_refuel_requirement = {
                'race_instance_id': 'sub:%d' % ROAD.ROAD_ATLANTA_SUB_SESSION_ID,
                'session_num': 0, 'refuels_required': 2}
            _CONTINUOUS.pop(('lap', LAP_REACHABLE_ADD, True), None)
            r = lap_race(LAP_REACHABLE_ADD)
        finally:
            bridge._driver_refuel_requirement = before
            _CONTINUOUS.pop(('lap', LAP_REACHABLE_ADD, True), None)
        self.assertEqual(r.logs_containing('REPEAT STOP HELD:'), [])
        self.assertEqual(len(post_stop.post(r)), 1)


class ContinuousTimedRace(unittest.TestCase):
    """Timed races have no BOX authority (fixed_target_authority: lap races only), so the Plan and
    its amount are what this repair can be held to."""

    def only_plan(self, r):
        plans = post_stop.post(r)
        self.assertEqual(len(plans), 1)
        self.assertEqual(r.by_trigger('strategy_plan_box_call'), [])
        return plans[0], plans[0]['options_snapshot']

    def test_unreachable_shortage_is_planned_with_the_count_of_this_frame(self):
        # leader offset 0.6: the count evaluated on lap 15 is 12, one more than lap 16 still needs.
        r, driver_laps = timed_race(7.0, 2640, 0.6)
        plan, snapshot = self.only_plan(r)
        self.assertEqual((snapshot['current_lap'], snapshot['crossings_to_finish']), (16, driver_laps - 16 + 1))
        self.assertGreaterEqual(snapshot['fuel_level_l'] + plan['set_fuel_l'],
                                BURN * (snapshot['crossings_to_finish'] - snapshot['lap_dist_pct']))

    def test_a_shortage_only_on_the_upper_forecast_does_not_command_a_stop(self):
        # finish +2.4 L on the real count; f9a6af3 planned 1 L, 1d25d43 planned 4 L.
        r, _ = timed_race(12.0, 2680, 0.9)
        self.assertTrue(r.logs_containing('REPEAT STOP HELD:'))
        self.assertEqual(post_stop.post(r), [])

    def test_a_necessary_stop_adds_the_upper_distance_once(self):
        r, driver_laps = timed_race(7.0, 2640, 0.2)
        plan, snapshot = self.only_plan(r)
        central = driver_laps - 16 + 1
        self.assertEqual((snapshot['crossings_to_finish'], snapshot['reserve_l']), (central, 0.5))
        need = BURN * (central - snapshot['lap_dist_pct']) + BURN      # central distance + one upper lap
        self.assertEqual(plan['set_fuel_l'], math.ceil(need - snapshot['fuel_level_l'] - 1e-9))

    def test_no_stop_is_planned_on_the_final_lap(self):
        for add, duration, offset in ((12.0, 2640, 0.6), (4.0, 2640, 0.6), (7.0, 2720, 0.9), (12.0, 2720, 0.9)):
            with self.subTest(add=add, duration=duration):
                r, driver_laps = timed_race(add, duration, offset)
                for plan in post_stop.post(r):
                    self.assertLess(plan['target_lap'], driver_laps)

    def test_reachable_shortage_is_held(self):
        r, _ = timed_race(TIMED_REACHABLE_ADD, 2640, 0.2)
        self.assertTrue(r.logs_containing('REPEAT STOP HELD:'))
        self.assertEqual(post_stop.post(r), [])

    def test_premise_the_held_stop_would_be_planned_without_the_gate(self):
        r, _ = timed_race(TIMED_REACHABLE_ADD, 2640, 0.2, gate=False)
        self.assertEqual(len(post_stop.post(r)), 1)


def full_distance_race(key, leader_lap_s, leader_offset, laps):
    """25 laps of 108 s without a stop; the overall leader (other car) at its own pace."""
    def frame(lap, pct, fuel, last, line, **kw):
        t = 100.0 + (lap - 1 + pct) * ROAD.LAP_S
        position = (t - 100.0) / leader_lap_s + leader_offset
        leader_lap = int(position) + 1
        return post_stop.rh.make_frame(
            SessionTime=t, Lap=lap, LapDistPct=pct, FuelLevel=fuel, LapLastLapTime=last,
            SessionLapsRemain=ROAD.LAPS_TOTAL - lap, SessionLapsTotal=ROAD.LAPS_TOTAL,
            CarIdxLap=[lap, leader_lap, lap], CarIdxLapDistPct=[pct, position % 1.0, 0.05],
            CarIdxLastLapTime=[108.0, leader_lap_s + (leader_lap % 5) * 0.01, 109.0], **kw)
    return _replay(key, continuous_frames(frame, 1, laps, 60.0), ROAD.ROAD_ATLANTA_SESSION_INFO, True)


class Acceptance(unittest.TestCase):
    """Real poll replays: the telemetry authority, the canonical finish, the fuel judgement and the
    milestone speech read one count (independently computed from the two paces)."""

    def counts(self, r):
        rows, notices, lap = {}, [], None
        for b in r.broadcasts:
            if b.get('type') == 'telemetry_live':
                lap = b.get('lap')
                fuel = (b.get('fuel_strategy') or {}).get('estimated_crossings_to_finish')
                rows.setdefault(lap, set()).add(b.get('finish_crossings_authority'))
                if fuel is not None:
                    rows[lap].add(fuel)
            elif b.get('type') == 'canonical_lifecycle_snapshot':
                at = (b.get('current_facts') or {}).get('current_lap')
                rows.setdefault(at, set()).add((b.get('finish') or {}).get('remaining_sf_crossings'))
            elif b.get('trigger') == 'final_lap_notice':
                notices.append((b.get('laps_remaining'), lap))
        return rows, notices

    def test_lead_lap_car_completes_every_lap(self):
        # leader 107 s, 0.1 lap ahead: never a full lap ahead, so the driver runs all 25 laps.
        rows, notices = self.counts(full_distance_race(('full', 107.0), 107.0, 0.1, 25))
        for lap in range(5, 26):
            self.assertEqual(rows[lap], {25 - lap + 1}, lap)
        self.assertEqual([n for n, _ in notices], [5, 3, 2, 1])
        self.assertIn(notices[-1][1], (24, 25), 'the final lap is announced as it starts, not a lap early')

    def test_lapped_car_in_a_lap_race_finishes_after_the_leader(self):
        # leader 100 s, 0.3 lap ahead: it finishes at 2470 s; the driver (108 s) next crosses at
        # 23 x 108 = 2484 s, so the driver completes 23 laps. A full lap down from lap 10 on.
        rows, notices = self.counts(full_distance_race(('lapped', 100.0), 100.0, 0.3, 23))
        for lap in range(5, 10):
            self.assertEqual(rows[lap], {25 - lap + 1}, lap)
        for lap in range(10, 24):
            self.assertEqual(rows[lap], {23 - lap + 1}, lap)
        self.assertEqual(notices[-1][0], 1)
        self.assertIn(notices[-1][1], (22, 23))

    def test_a_shortage_in_the_last_two_laps_is_planned_before_the_final_lap(self):
        # after the stop there is enough; 3 L disappear as lap 24 starts (about 5.2 L left, 5.8 L needed).
        original = post_stop.rh.make_frame

        def leaking(**kw):
            if kw.get('Lap', 0) >= 24:
                kw['FuelLevel'] = max(0.0, kw['FuelLevel'] - 3.0)
            return original(**kw)
        post_stop.rh.make_frame = leaking
        _CONTINUOUS.pop(('lap', 12.0, True), None)
        try:
            r = lap_race(12.0)
        finally:
            post_stop.rh.make_frame = original
            _CONTINUOUS.pop(('lap', 12.0, True), None)
        plan = post_stop.post(r)[-1]
        self.assertEqual((plan['decided_at_lap'], plan['target_lap']), (24, 24))
        boxes = [b for b in r.by_trigger('strategy_plan_box_call') if b['decision_id'] == plan['decision_id']]
        self.assertEqual(len(boxes), 1)
        proof = boxes[0]['authority_proof']['fuel_inputs']
        self.assertGreaterEqual(proof['fuel_level_l'] + plan['set_fuel_l'],
                                proof['avg_fuel_per_lap_l'] * (2 - proof['lap_dist_pct']))


if __name__ == '__main__':
    unittest.main(verbosity=2)
