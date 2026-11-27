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
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import bridge  # noqa: E402
import driver_pit_event  # noqa: E402,F401
import fuel_strategy as fs  # noqa: E402
import tests_wo019_post_stop_plan as post_stop  # noqa: E402

# Step fixture (it drives lap 15 again after the stop): the finish fuel is about `add - 12.5` L.
# 12.0 L ends 0.5 L short, which saving covers right after the stop.
SAVE_REACHABLE_ADD = 12.0
# Held right after the stop, and later no longer coverable by saving.
LATE_RELEASE_ADD = 9.0
# Continuous replays (finish fuel: lap race `add - 9.6`).
LAP_REACHABLE_ADD = 9.8
TIMED_REACHABLE_ADD = 12.7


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
    def test_save_reachable_after_refuel_commits_no_plan_and_no_box(self):
        r = post_stop.run(SAVE_REACHABLE_ADD)
        self.assertTrue(r.logs_containing('REPEAT STOP HELD:'),
                        'premise: the synthetic stop is short but reachable by saving')
        self.assertEqual(post_stop.post(r), [])
        self.assertEqual(r.by_trigger('strategy_plan_box_call'), [])

    def test_premise_without_the_gate_the_same_stop_commits_a_plan(self):
        original = bridge.hold_repeat_fuel_stop
        bridge.hold_repeat_fuel_stop = lambda **kw: False
        try:
            r = post_stop.rh.replay(post_stop.frames(SAVE_REACHABLE_ADD),
                                    session_info=post_stop.road.ROAD_ATLANTA_SESSION_INFO)
        finally:
            bridge.hold_repeat_fuel_stop = original
        self.assertEqual(len(post_stop.post(r)), 1)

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

    def test_required_second_refuel_is_not_held(self):
        before = bridge._driver_refuel_requirement
        try:
            frames = post_stop.frames(SAVE_REACHABLE_ADD)
            bridge._driver_refuel_requirement = {'race_instance_id': 'sub:%d' % post_stop.road.ROAD_ATLANTA_SUB_SESSION_ID,
                                                 'session_num': 0, 'refuels_required': 2}
            r = post_stop.rh.replay(frames, session_info=post_stop.road.ROAD_ATLANTA_SESSION_INFO)
        finally:
            bridge._driver_refuel_requirement = before
        self.assertEqual(r.logs_containing('REPEAT STOP HELD:'), [])
        self.assertEqual(len(post_stop.post(r)), 1)


class Crossings(unittest.TestCase):
    def now(self, **kw):
        args = dict(is_time_race=False, legacy_laps_remaining=9, fuel_strategy=None,
                    timed_evaluation=None, current_lap=16)
        args.update(kw)
        return bridge.repeat_stop_crossings(**args)

    def test_lap_race_counts_the_lap_being_run(self):
        # lap 16 of 25: the same N-L+1 as the BOX authority and the canonical finish.
        self.assertEqual(self.now(), (10, None))
        self.assertEqual(self.now(legacy_laps_remaining=0, current_lap=25), (1, None))
        inputs = post_stop.fta.build_inputs(
            race_instance_id='sub:1', session_num=0, source_frame_sequence=1, session_time_s=1.0,
            current_lap=16, total_laps=25, lap_dist_pct=0.5, fuel_level_l=20.0, avg_fuel_per_lap_l=2.9,
            clean_laps_sampled=5, effective_capacity_l=60.0, driver_pit_sequence=1, is_lap_race=True)
        self.assertEqual(self.now()[0], inputs['crossings_to_finish'])
        self.assertEqual(self.now(legacy_laps_remaining=None), (None, None))

    def test_timed_race_removes_laps_started_since_the_evaluation(self):
        live = {'estimated_crossings_to_finish': 11, 'evaluated_lap': 15}
        upper = {'crossings_upper': 13}
        for lap, want in ((15, (11, 13)), (16, (10, 12)), (26, (None, 2)), (40, (None, None))):
            self.assertEqual(self.now(is_time_race=True, fuel_strategy=live, timed_evaluation=upper,
                                      current_lap=lap), want)
        provisional = {'provisional_laps_to_time_expiry': 8, 'evaluated_lap': 16}
        self.assertEqual(self.now(is_time_race=True, fuel_strategy=provisional), (8, None))

    def test_worst_count(self):
        self.assertEqual(bridge.worst_crossings(10, 12), 12)
        self.assertEqual(bridge.worst_crossings(10, None), 10)
        self.assertEqual(bridge.worst_crossings(10, 9), 10)
        self.assertIsNone(bridge.worst_crossings(None, 12))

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
        self.assertGreaterEqual(snapshot['fuel_level_l'] + plan['set_fuel_l'], BURN * snapshot['crossings_to_finish'])

    def test_amount_covers_the_upper_count_that_made_the_stop_necessary(self):
        # forecast 11 crossings (reached with saving to spare), upper 12: f9a6af3 planned "set 1 L".
        r, _ = timed_race(12.0, 2680, 0.9)
        plan, snapshot = self.only_plan(r)
        self.assertEqual(snapshot['crossings_to_finish'], 12)
        self.assertGreaterEqual(snapshot['fuel_level_l'] + plan['set_fuel_l'], BURN * 12)

    def test_reachable_shortage_is_held(self):
        r, _ = timed_race(TIMED_REACHABLE_ADD, 2640, 0.2)
        self.assertTrue(r.logs_containing('REPEAT STOP HELD:'))
        self.assertEqual(post_stop.post(r), [])

    def test_premise_the_held_stop_would_be_planned_without_the_gate(self):
        r, _ = timed_race(TIMED_REACHABLE_ADD, 2640, 0.2, gate=False)
        self.assertEqual(len(post_stop.post(r)), 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
