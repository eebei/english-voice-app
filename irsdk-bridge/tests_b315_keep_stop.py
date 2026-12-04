#!/usr/bin/env python3
"""Build 315 (inspector R-B315-1, real poll replay): a repeat stop planned after a refuel stays when the
burn drops for a few laps and comes back, and its box call still comes. Nothing retracts it automatically."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import tests_b314_repeat_stop as rs  # noqa: E402


def uneven_race(add, after):
    """R-B315-1（検査の再生）：給油後に数周だけ消費が下がり、その後戻る。after = {lap: burn}。"""
    road, post = rs.ROAD, rs.post_stop

    def frame(lap, pct, fuel, last, line, **kw):
        frame.t += 1.0
        return post.rh.make_frame(
            SessionTime=frame.t, Lap=lap, LapDistPct=pct, FuelLevel=fuel, LapLastLapTime=last,
            SessionLapsRemain=road.LAPS_TOTAL - lap, SessionLapsTotal=road.LAPS_TOTAL, **kw)
    frame.t = 100.0
    out = rs.continuous_frames(frame, 1, 14, 60.0)
    visit, fuel, t, _ = road.pit_visit(lap=15, fuel_before=60.0 - rs.BURN * 14, fuel_added=add,
                                       start_time=frame.t + 1.0)
    frame.t = t
    out += visit + [frame(16, 0.01, fuel - rs.BURN * 0.01, rs._lap_time(14), True)]
    for lap in range(16, road.LAPS_TOTAL + 1):
        burn = after.get(lap, rs.BURN)
        for i in range(10):
            pct = (i + 0.5) / 10
            out.append(frame(lap, pct, max(0.0, fuel - burn * pct), rs._lap_time(lap - 1), False))
        fuel -= burn
        out.append(frame(lap + 1, 0.01, max(0.0, fuel - burn * 0.01), rs._lap_time(lap), True))
    return rs._replay(('uneven', add, tuple(sorted(after.items()))), out, road.ROAD_ATLANTA_SESSION_INFO, True)


def burns(*parts):
    return {lap: v for a, z, v in parts for lap in range(a, z + 1)}


class BurnComesBack(unittest.TestCase):
    CASES = ((6.0, burns((16, 19, 2.0), (20, 25, 2.95))), (5.0, burns((16, 19, 1.8), (20, 25, 2.9))),
             (4.0, burns((16, 18, 1.6), (19, 25, 2.9))), (6.0, burns((16, 19, 2.2), (20, 25, 2.9))))

    def test_a_short_saving_stretch_does_not_retract_the_stop(self):
        for add, after in self.CASES:
            with self.subTest(add=add, after=after[16]):
                r = uneven_race(add, after)
                self.assertEqual(r.by_trigger('repeat_stop_withdrawn'), [])
                self.assertTrue(r.by_trigger('strategy_plan_box_call'), 'the box call must still come')


if __name__ == '__main__':
    unittest.main()
