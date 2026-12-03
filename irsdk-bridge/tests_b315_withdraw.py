#!/usr/bin/env python3
"""Build 315: a repeat-stop Plan registered after a refuel is withdrawn once the fuel on board clearly
reaches the finish (real poll replay), and is never withdrawn when the driver agreed or it is needed."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import bridge  # noqa: E402
import tests_b314_repeat_stop as rs  # noqa: E402

ADD, SAVED_BURN = 6.0, 1.7


def saving_race(after_burn):
    """25-lap race, stop on lap 15 adding 6 L (3.6 L short at 2.9 L/lap), then `after_burn` per lap."""
    road, post = rs.ROAD, rs.post_stop

    def frame(lap, pct, fuel, last, line, **kw):
        frame.t += 1.0
        return post.rh.make_frame(
            SessionTime=frame.t, Lap=lap, LapDistPct=pct, FuelLevel=fuel, LapLastLapTime=last,
            SessionLapsRemain=road.LAPS_TOTAL - lap, SessionLapsTotal=road.LAPS_TOTAL, **kw)
    frame.t = 100.0
    out = rs.continuous_frames(frame, 1, 14, 60.0)
    visit, fuel, t, _ = road.pit_visit(lap=15, fuel_before=60.0 - rs.BURN * 14, fuel_added=ADD,
                                       start_time=frame.t + 1.0)
    frame.t = t
    out += visit + [frame(16, 0.01, fuel - rs.BURN * 0.01, rs._lap_time(14), True)]
    fuel -= rs.BURN
    for lap in range(17, road.LAPS_TOTAL + 1):
        burn = after_burn
        for i in range(rs.PER_LAP_FRAMES):
            pct = (i + 0.5) / rs.PER_LAP_FRAMES
            out.append(frame(lap, pct, max(0.0, fuel - burn * pct), rs._lap_time(lap - 1), False))
        fuel -= burn
        out.append(frame(lap + 1, 0.01, max(0.0, fuel - burn * 0.01), rs._lap_time(lap), True))
    return rs._replay(('withdraw', after_burn), out, road.ROAD_ATLANTA_SESSION_INFO, True)


class Replay(unittest.TestCase):
    def test_plan_is_withdrawn_once_saving_makes_it_unneeded(self):
        r = saving_race(SAVED_BURN)
        self.assertEqual(len(rs.post_stop.post(r)), 1, 'premise: a repeat stop was planned')
        said = r.by_trigger('repeat_stop_withdrawn')
        self.assertEqual(len(said), 1)
        self.assertEqual(said[0]['decision_id'], rs.post_stop.post(r)[0]['decision_id'])
        self.assertTrue(r.logs_containing('REPEAT STOP WITHDRAWN:'))
        order = [m.get('trigger') for m in r.broadcasts if isinstance(m, dict) and m.get('trigger')]
        after = order[order.index('repeat_stop_withdrawn') + 1:]
        self.assertNotIn('strategy_plan_box_call', after)
        self.assertNotIn('strategy_plan_decision', after)
        last = [m for m in r.broadcasts if isinstance(m, dict) and m.get('type') == 'telemetry_live'][-1]
        self.assertFalse(last.get('active_plan_decision_id'))

    def test_a_needed_plan_stays(self):
        r = saving_race(rs.BURN)
        self.assertEqual(len(rs.post_stop.post(r)), 1)
        self.assertEqual(r.by_trigger('repeat_stop_withdrawn'), [])


class Record:
    def __init__(self, phase='active', registered='active', seq=1):
        self.decision_id, self.phase, self.registered_phase = 'd', phase, registered
        self.registered_driver_pit_sequence = seq
        self.plan_basis, self.options_snapshot = {}, {}


class Rule(unittest.TestCase):
    def ok(self, record=None, **kw):
        base = dict(pit_events_store=self.store, requirement=None, race_instance_id='r', session_num=2,
                    driver_pit_sequence=1, fuel_level_l=30.0, avg_fuel_per_lap_l=3.0, crossings=8,
                    crossings_upper=9, lap_dist_pct=0.0, multi_stop=False, confirmed_counts=True)
        base.update(kw)
        return bridge.repeat_stop_withdrawable(record or Record(), **base)

    def setUp(self):
        self.store = {}
        original = bridge.count_refuels
        bridge.count_refuels = lambda store: 1
        self.addCleanup(setattr, bridge, 'count_refuels', original)

    def test_clearly_enough_is_withdrawable(self):
        self.assertTrue(self.ok())

    def test_never_withdrawn(self):
        self.assertFalse(self.ok(Record('active', 'awaiting_driver')), 'driver agreed')
        self.assertFalse(self.ok(Record(seq=0)), 'made before the last stop')
        self.assertFalse(self.ok(confirmed_counts=False), 'provisional counts')
        self.assertFalse(self.ok(multi_stop=True))
        self.assertFalse(self.ok(fuel_level_l=27.5), 'reaches only with less than the extra margin')
        self.assertFalse(self.ok(crossings_upper=10), 'upper count needs the stop')
        self.assertFalse(self.ok(requirement={'race_instance_id': 'r', 'session_num': 2, 'refuels_required': 2}))

    def test_must_persist(self):
        since, now = bridge.step_repeat_stop_withdrawal(None, 'd', True, 100.0)
        self.assertFalse(now)
        since, now = bridge.step_repeat_stop_withdrawal(since, 'd', True, 109.0)
        self.assertFalse(now)
        self.assertTrue(bridge.step_repeat_stop_withdrawal(since, 'd', True, 110.5)[1])
        self.assertEqual(bridge.step_repeat_stop_withdrawal(since, 'd', False, 110.5), (None, False))


if __name__ == '__main__':
    unittest.main()
