#!/usr/bin/env python3
"""R-B314-4: after a refuel, no automatic further stop Plan while saving reaches the finish.

Real poll replay (replay_harness) of the synthetic Road Atlanta early stop (L15): only the
litres added differ. Decision/BOX output is read from the real loop, never injected.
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

# fuel at pit entry is 19.4 L; the shortage after the stop is about 0.1 L per lap (< 7%).
SAVE_REACHABLE_ADD = 9.0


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

    def test_premise_without_the_gate_the_same_stop_commits_a_plan_and_a_box(self):
        original = bridge.hold_repeat_fuel_stop
        bridge.hold_repeat_fuel_stop = lambda **kw: False
        try:
            r = post_stop.rh.replay(post_stop.frames(SAVE_REACHABLE_ADD),
                                    session_info=post_stop.road.ROAD_ATLANTA_SESSION_INFO)
        finally:
            bridge.hold_repeat_fuel_stop = original
        self.assertEqual(len(post_stop.post(r)), 1)
        self.assertEqual(len(r.by_trigger('strategy_plan_box_call')), 1)

    def test_hold_released_when_saving_no_longer_reaches_plans_from_a_fresh_recalculation(self):
        # 7.1 L: saving covers it right after the stop; later the per-lap shortage grows past it.
        r = post_stop.run(7.1)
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
        self.assertEqual(len(r.by_trigger('strategy_plan_box_call')), 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
