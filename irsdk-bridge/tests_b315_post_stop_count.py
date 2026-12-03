#!/usr/bin/env python3
"""Build 315 (Monza 12/3 21:25): after a stop in a timed race with no usable leader reference,
the provisional lap count (time-to-zero laps plus one possible final lap) must not be the central
count that commands another stop.

Saved values from the field log: 26.832 L, 3.623 L/lap, 659.4 s left at the start of lap 14,
~108.4 s/lap. The car really needed 7 crossings and finished with about 1.9 L.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import bridge  # noqa: E402
import fuel_strategy as fs  # noqa: E402
import tests_b314_repeat_stop as rs  # noqa: E402

BURN, FUEL, PCT = 3.623, 26.65, 0.0706       # the frame that registered the Plan


def counts():
    provisional = fs.estimate_timed_fuel_provisional(FUEL, BURN, 659.4, 108.4, 5)
    return provisional, bridge.repeat_stop_crossings(
        is_time_race=True, lap_crossings=(None, None), timed_evaluation=None, current_lap=14,
        fuel_strategy={'provisional_laps_to_time_expiry': provisional['estimated_laps'],
                       'evaluated_lap': 14})


class MonzaPostStop(unittest.TestCase):
    def test_central_is_the_real_count_and_the_extra_lap_stays_upper(self):
        provisional, got = counts()
        self.assertEqual(provisional['estimated_laps'], 8)
        self.assertEqual(got, (7, 8))

    def test_no_repeat_stop_is_commanded(self):
        central = counts()[1][0]
        self.assertIs(fs.repeat_stop_not_required(FUEL, BURN, central, None, PCT), True)
        self.assertIs(fs.repeat_stop_not_required(FUEL, BURN, 8, None, PCT), False,
                      'premise: with the upper count as central the field Plan was allowed')

    def test_a_stop_that_is_needed_still_loads_the_upper_distance(self):
        central, upper = counts()[1]
        reserve = fs.stop_reserve_l(BURN, central, upper)
        self.assertAlmostEqual(BURN * (central - PCT) + reserve, BURN * (upper - PCT), places=3)


def lost_leader_race(add, lost_from=10, lost_to=18, duration=2640, offset=0.2):
    """Real poll replay: timed race, stop on lap 15, no usable leader position on laps lost_from..lost_to."""
    road, post = rs.ROAD, rs.post_stop
    info = road.ROAD_ATLANTA_SESSION_INFO.replace(
        'SessionLaps: %d' % road.LAPS_TOTAL, 'SessionLaps: unlimited').replace(
        'SessionTime: unlimited', 'SessionTime: %.4f sec' % duration)
    leader = 107.0

    def frame(lap, pct, fuel, last, line, **kw):
        t = 100.0 + (lap - 1 + pct) * road.LAP_S
        position = (t - 100.0) / leader + offset
        lost = lost_from <= lap <= lost_to
        return post.rh.make_frame(
            SessionTime=t, Lap=lap, LapDistPct=pct, FuelLevel=fuel, LapLastLapTime=last,
            SessionTimeRemain=max(0.0, duration - (t - 100.0)), SessionLapsTotal=32767,
            SessionLapsRemain=32767,
            CarIdxLapDistPct=[pct, -1.0 if lost else position % 1.0, 0.05],
            CarIdxLap=[lap, -1 if lost else int(position) + 1, lap],
            CarIdxLastLapTime=[108.0, leader + (int(position) % 5) * 0.01, 109.0], **kw)

    driver_laps = 25
    out = rs.continuous_frames(frame, 1, 14, 60.0)
    fuel = 60.0 - rs.BURN * 14
    for i in range(7):
        out.append(frame(15, 0.95 + i * 0.001, fuel, rs._lap_time(14), False, OnPitRoad=True,
                         Speed=18.0 if i < 2 else 0.0))
    fuel += add
    out.append(frame(15, 0.99, fuel, rs._lap_time(14), False, Speed=22.0))
    out.append(frame(16, 0.01, fuel - rs.BURN * 0.01, rs._lap_time(14), True))
    out += rs.continuous_frames(frame, 16, driver_laps, fuel)
    return rs._replay(('lost', add, lost_from, lost_to), out, info, True)


class Replay(unittest.TestCase):
    # at the lap-16 line: 19.4 + add L, 10 crossings really left (29.0 L), the provisional count says 11.
    def test_a_car_that_reaches_on_the_central_count_gets_no_stop(self):
        r = lost_leader_race(10.0)
        self.assertEqual(rs.post_stop.post(r), [])
        self.assertEqual(r.by_trigger('strategy_plan_box_call'), [])
        self.assertTrue(r.logs_containing('REPEAT STOP HELD:'))

    def test_provisional_counts_are_published_while_the_leader_is_lost(self):
        live = [m for m in lost_leader_race(10.0).broadcasts if isinstance(m, dict) and m.get('type') == 'telemetry_live']
        after = [m for m in live if m.get('lap') == 16 and m.get('on_pit_road') is False]
        self.assertTrue(after)
        for m in after:
            fs_ = m.get('fuel_strategy') or {}
            self.assertIsNone(fs_.get('estimated_crossings_to_finish'), 'premise: no leader reference')
            central, upper = fs_['provisional_crossings']
            self.assertEqual(central + 1, upper)
        later = [m for m in live if m.get('lap') == 19]
        self.assertIsNone((later[-1].get('fuel_strategy') or {}).get('provisional_crossings'), 'confirmed counts replace it')

    def test_a_car_that_cannot_reach_is_still_planned(self):
        r = lost_leader_race(6.0)
        plans = rs.post_stop.post(r)
        self.assertEqual(len(plans), 1)
        snapshot = plans[0]['options_snapshot']
        self.assertGreaterEqual(snapshot['fuel_level_l'] + plans[0]['set_fuel_l'],
                                rs.BURN * (snapshot['crossings_to_finish'] - snapshot['lap_dist_pct']))


if __name__ == '__main__':
    unittest.main()
