#!/usr/bin/env python3
"""Build 315（Monza 12/3 #31）：前後の秒差はSDKの推定到達時間から作る。距離×自分の直前ラップではない。"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import relative_gap as rg  # noqa: E402
import replay_harness as rh  # noqa: E402
import tests_wo001_road_atlanta_fixture as road  # noqa: E402

GT3, GTP = 108.0, 95.0


def gap(player_pct, other_pct, player_lap=GT3, other_lap=GT3, pest=None, oest=None):
    # 既定の推定到達時間は「周内位置×そのクラスの基準」。
    pest = player_pct * player_lap if pest is None else pest
    oest = other_pct * other_lap if oest is None else oest
    return rg.relative_gap_s(0, 1, [pest, oest], [player_pct, other_pct], [player_lap, other_lap])


class SameClass(unittest.TestCase):
    def test_sign_and_value(self):
        self.assertAlmostEqual(gap(0.50, 0.52), -2.16, places=2)      # 前
        self.assertAlmostEqual(gap(0.50, 0.48), 2.16, places=2)       # 後ろ

    def test_across_the_start_finish_line(self):
        self.assertAlmostEqual(gap(0.99, 0.01), -2.16, places=2)
        self.assertAlmostEqual(gap(0.01, 0.99), 2.16, places=2)

    def test_the_sdk_time_wins_over_distance(self):
        # 低速区間：距離は1%だが、推定到達時間の差は2.0秒。
        self.assertAlmostEqual(gap(0.50, 0.49, pest=60.0, oest=58.0), 2.0, places=2)


class FasterClass(unittest.TestCase):
    def test_a_faster_car_behind_is_measured_on_its_own_class_time(self):
        got = gap(0.50, 0.47, other_lap=GTP)
        self.assertAlmostEqual(got, 0.03 * GTP, places=2)
        self.assertLess(got, 0.03 * 110.0, '距離×自分の直前ラップ（遅いクラス）より短い')

    def test_across_the_line_uses_the_chasing_class_lap(self):
        self.assertAlmostEqual(gap(0.01, 0.98, other_lap=GTP), 0.03 * GTP, places=2)

    def test_a_faster_car_ahead_is_measured_on_the_players_time(self):
        self.assertAlmostEqual(gap(0.50, 0.53, other_lap=GTP), -0.03 * GT3, places=2)


class Missing(unittest.TestCase):
    def test_no_value_is_invented(self):
        self.assertIsNone(rg.relative_gap_s(0, 1, [1.0, 2.0], [0.1, 0.2], {0: GT3}))
        self.assertIsNone(rg.relative_gap_s(0, 1, None, [0.1, 0.2], [GT3, GT3]))
        self.assertIsNone(rg.relative_gap_s(0, 1, [1.0, 2.0], [0.1, -1.0], [GT3, GT3]))
        self.assertIsNone(rg.relative_gap_s(0, 1, [1.0, 2.0], [0.1, 0.2], [GT3, 0.0]))

    def test_side_by_side_is_zero_and_a_contradiction_is_unknown(self):
        self.assertEqual(gap(0.5000, 0.5001, pest=54.0, oest=53.9), 0.0)
        self.assertIsNone(gap(0.50, 0.52, pest=54.0, oest=50.0))


def multiclass_info(class_est):
    """Car 1 = faster GTP, car 2 = same-class GT3. class_est: put CarClassEstLapTime into the session YAML."""
    info = road.ROAD_ATLANTA_SESSION_INFO.replace(
        'CarClassShortName: GT3', 'CarClassShortName: GT3\n   CarClassRelSpeed: 1'
        + ('\n   CarClassEstLapTime: 108.0000' if class_est else ''))
    start, end = info.index(' - CarIdx: 1'), info.index(' - CarIdx: 2')
    car = (info[start:end].replace('CarClassID: 100', 'CarClassID: 200')
           .replace('CarClassShortName: GT3', 'CarClassShortName: GTP')
           .replace('CarClassRelSpeed: 1', 'CarClassRelSpeed: 2')
           .replace('CarClassEstLapTime: 108.0000', 'CarClassEstLapTime: 95.0000'))
    return info[:start] + car + info[end:]


def multiclass_replay(class_est):
    """Real poll loop. GTP closes from behind; the player's last lap (112 s) differs from both class times."""
    frames = []
    for i in range(120):
        behind = max(0.01, 0.100 - 0.003 * max(0, i - 40))      # GTP, laps behind
        own = 2.2 + i / 108.0
        progress = [own, own - behind, own - 0.10]
        laps = [int(v) for v in progress]
        pct = [v - int(v) for v in progress]
        frames.append(rh.make_frame(
            SessionTime=1000 + i, Lap=laps[0], LapDistPct=pct[0], LapLastLapTime=112.0, FuelLevel=45 - .02 * i,
            PlayerCarPosition=2, PlayerCarClassPosition=1, CarIdxLap=laps,
            CarIdxLapCompleted=[v - 1 for v in laps], CarIdxLapDistPct=pct,
            CarIdxEstTime=[pct[0] * 108.0, pct[1] * 95.0, pct[2] * 108.0],
            CarIdxLastLapTime=[112.0, 96.0, 112.0], CarIdxTrackSurface=[3, 3, 3],
            CarIdxClassPosition=[1, 1, 2], CarIdxPosition=[2, 1, 3], CarIdxOnPitRoad=[False] * 3))
    result = rh.replay(frames, session_info=multiclass_info(class_est))
    return result, [b for b in result.broadcasts if b.get('trigger') == 'multiclass']


class RealPoll(unittest.TestCase):
    def test_a_faster_class_call_speaks_the_sdk_gap(self):
        result, calls = multiclass_replay(True)
        self.assertTrue(calls)
        checks = result.logs_containing('REL GAP CHECK multiclass')
        self.assertEqual(len(checks), len(calls))
        for call, line in zip(calls, checks):
            self.assertIn('source=sdk_est_time', line)
            distance = float(line.split('distance_estimate=')[1].split()[0])
            self.assertAlmostEqual(call['delta'], distance * 95.0 / 112.0, delta=0.15)

    def test_without_class_times_the_old_distance_estimate_is_labelled(self):
        result, calls = multiclass_replay(False)
        self.assertTrue(calls)
        self.assertTrue(all('source=distance_estimate' in l
                            for l in result.logs_containing('REL GAP CHECK multiclass')))

    def test_the_adjacent_same_class_car_uses_the_sdk_gap(self):
        result, _ = multiclass_replay(True)
        live = [b['gap_behind'] for b in result.broadcasts
                if b.get('type') == 'telemetry_live' and isinstance(b.get('gap_behind'), (int, float))]
        self.assertTrue(live)
        self.assertAlmostEqual(live[-1], 0.10 * 108.0, delta=0.15)     # distance x last lap would say 11.2

    def test_the_same_class_gap_is_recorded_with_its_sdk_source(self):
        result, _ = multiclass_replay(True)
        lines = result.logs_containing('REL GAP CHECK same_class side=behind')
        self.assertTrue(lines)
        self.assertIn('idx=2 ', lines[-1])
        self.assertIn('source=sdk_est_time', lines[-1])
        self.assertIn('class_lap_other=108.0', lines[-1])
        self.assertAlmostEqual(float(lines[-1].split(' gap=')[1].split()[0]), 0.10 * 108.0, delta=0.15)


if __name__ == '__main__':
    unittest.main()
