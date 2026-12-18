"""320 P-1: the learned pit-box position never crosses a session boundary.

Replays the REAL bridge loop. Source: 12/18 Monza field log
(OMORAY-bridge-debug-20261218-1452.log): practice learned the box at
LapDistPct 0.0121; the race countdown (100/50/20 m) reused it although the
race stall was 0.0278 - about 90 m further on.
"""
import unittest

import replay_harness as rh

TRACK_M = 5751.0
PRACTICE_BOX, RACE_BOX = 0.0121, 0.0278

INFO = rh.SESSION_INFO.replace('TrackLength: 5.793 km', 'TrackLength: 5.751 km').replace(
    """ - SessionNum: 0
   SessionType: Race""",
    """ - SessionNum: 0
   SessionType: Practice
   SessionLaps: unlimited
   SessionTime: unlimited
 - SessionNum: 2
   SessionType: Race""")


def at(meters_before_line_box, box):
    """LapDistPct that is `meters` short of `box`."""
    return (box - meters_before_line_box / TRACK_M) % 1.0


def pit_visit(session, box, sub=None, t0=100.0):
    """Drive down the pit lane from 200 m out and stop in the stall at `box`."""
    frames, t = [], t0
    base = dict(SessionNum=session, IsOnTrack=True, OnPitRoad=True, Speed=20.0)
    frames.append(rh.make_frame(SessionNum=session, OnPitRoad=False, PlayerTrackSurface=3,
                                LapDistPct=at(600, box), SessionTime=t))
    for meters in (200, 160, 130, 110, 90, 70, 55, 40, 30, 15, 5):
        t += 1.0
        frames.append(rh.make_frame(PlayerTrackSurface=2, LapDistPct=at(meters, box), SessionTime=t, **base))
    for _ in range(3):
        t += 1.0
        frames.append(rh.make_frame(PlayerTrackSurface=1, LapDistPct=box, SessionTime=t,
                                    **dict(base, Speed=0.0)))
    # leave the lane
    for _ in range(3):
        t += 1.0
        frames.append(rh.make_frame(SessionNum=session, OnPitRoad=False, PlayerTrackSurface=3,
                                    LapDistPct=(box + 0.05) % 1.0, SessionTime=t))
    return frames


def run(frames, info=INFO):
    result = rh.replay(frames, session_info=info)
    return result, [(b.get('trigger'), b.get('meters')) for b in result.broadcasts
                    if b.get('trigger') in ('pit_box_countdown', 'pit_box_here')]


class PitBoxScope(unittest.TestCase):
    def test_same_session_second_visit_counts_down(self):
        _, calls = run(pit_visit(2, RACE_BOX, t0=100) + pit_visit(2, RACE_BOX, t0=400))
        self.assertEqual(calls, [('pit_box_here', None), ('pit_box_countdown', 100),
                                 ('pit_box_countdown', 50), ('pit_box_countdown', 20),
                                 ('pit_box_here', None)])

    def test_monza_practice_position_is_not_used_in_the_race(self):
        _, calls = run(pit_visit(0, PRACTICE_BOX, t0=100) + pit_visit(2, RACE_BOX, t0=400))
        # unlearned in the race: no distances at all, the arrival call still works
        self.assertEqual(calls, [('pit_box_here', None), ('pit_box_here', None)])

    def test_race_relearns_its_own_position(self):
        result, calls = run(pit_visit(0, PRACTICE_BOX, t0=100) + pit_visit(2, RACE_BOX, t0=400)
                            + pit_visit(2, RACE_BOX, t0=700))
        self.assertEqual([c for c in calls if c[0] == 'pit_box_countdown'],
                         [('pit_box_countdown', 100), ('pit_box_countdown', 50), ('pit_box_countdown', 20)])
        learned = result.logs_containing('PIT BOX learned')
        self.assertTrue(learned[-1].find('%.4f' % RACE_BOX) >= 0, learned)

    def test_sdk_stall_position_is_logged_for_comparison_only(self):
        info = INFO.replace(' DriverCarIdx: 0\n', ' DriverCarIdx: 0\n DriverPitTrkPct: 0.5000\n')
        result, calls = run(pit_visit(2, RACE_BOX, t0=100), info)
        self.assertEqual(calls, [('pit_box_here', None)])   # not used for distances
        self.assertTrue(result.logs_containing('PIT BOX sdk_reference=0.5000'), result.logs_containing('PIT BOX'))

    def test_telemetry_live_carries_own_lap_position(self):
        # 320 P-2：画面側が「退出から1周」を距離で測るための値。
        result, _ = run(pit_visit(2, RACE_BOX, t0=100))
        live = [b for b in result.broadcasts if b.get('type') == 'telemetry_live']
        self.assertTrue(live and all('lap_dist_pct' in b for b in live), live[:1])
        self.assertAlmostEqual(live[-1]['lap_dist_pct'], (RACE_BOX + 0.05) % 1.0, places=4)

    def test_telemetry_live_names_the_flag_condition_of_the_calibration(self):
        # 320 P-3：黄旗中は黄旗の記録を見ているので、その条件も一緒に送る。
        for flags, expected in ((0, 'green'), (0x4000, 'caution')):
            frames = pit_visit(2, RACE_BOX, t0=100)
            for f in frames:
                f['SessionFlags'] = flags
            result, _ = run(frames)
            live = [b for b in result.broadcasts if b.get('type') == 'telemetry_live']
            self.assertEqual({b.get('pit_loss_caution_state') for b in live}, {expected})


if __name__ == '__main__':
    unittest.main()
