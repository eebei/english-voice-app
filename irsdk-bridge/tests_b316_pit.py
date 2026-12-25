#!/usr/bin/env python3
"""Build 316 ピット実測：給油のみの適格実測、二重計上なしの分離、練習→本戦の再取得、訂正、予測誤差。外部通信0。"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pit_loss_calibrator as plc  # noqa: E402

TRACK, CAR = 'monza full', 'Mercedes-AMG GT3'


def pit(litres, stall, lane, n, **extra):
    base = {'track': TRACK, 'car_model': CAR, 'caution_state': 'green', 'pit_entry_pct': .98, 'pit_exit_pct': .06,
            'lane_total_s': lane, 'stall_s': stall, 'fuel_added_l': litres, 'tire_service': 'none', 'repair_s': 0,
            'classification': 'calibration', 'race_instance_id': 'practice', 'session_num': 0,
            'driver_pit_sequence': n, 'decision_id': 'd%d' % n}
    base.update(extra)
    return base


def normals(c, count=3, seconds=8.0):
    record = c._record(TRACK, CAR, 'green')
    record['normal_samples'] = [{'normal_segment_s': seconds} for _ in range(count)]


class Model(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, 'p.json')
        self.c = plc.PitLossCalibrator(self.path)

    def tearDown(self):
        self.dir.cleanup()

    def model(self, c=None):
        return (c or self.c).get_summary(TRACK, CAR, 'green', cust_id=7)['pit_model']

    def practice(self):
        # 固定4秒＋0.4秒/L、レーン走行は通常区間より15秒長い。
        self.c.add_pit_sample(pit(10, 8.0, 31.0, 1))
        normals(self.c)
        self.c.add_pit_sample(pit(30, 16.0, 39.0, 2))

    def test_first_race_without_measurement_has_nothing(self):
        self.assertIsNone(self.c.get_summary(TRACK, CAR, 'green'))

    def test_one_fuel_only_stop_is_service_time_only(self):
        self.c.add_pit_sample(pit(10, 8.0, 31.0, 1))
        model = self.model()
        self.assertEqual(model['stage'], 'service_only')
        self.assertFalse(model['fuel_service']['available'])
        self.assertEqual(model['last_fuel_only']['stall_s'], 8.0)

    def test_lane_transit_excludes_each_stops_own_stationary_time(self):
        self.practice()
        model = self.model()
        self.assertEqual(model['stage'], 'full')
        self.assertEqual(model['lane_transit_s']['median'], 15.0)
        self.assertEqual((model['fuel_service']['fuel_rate_s_per_l'], model['fuel_service']['fixed_stall_s']), (0.4, 4.0))

    def test_tyres_repairs_penalties_and_unverified_stops_do_not_mix_in(self):
        self.practice()
        before = self.model()
        for n, extra in enumerate(({'tire_service': 'changed'}, {'tire_service': 'unknown'}, {'repair_s': 20},
                                   {'black_flag': True}, {'classification': 'drive_through'}), 3):
            self.c.add_pit_sample(pit(20, 40.0, 70.0, n, **extra))
        after = self.model()
        self.assertEqual(after['fuel_only_sample_count'], 2)
        self.assertEqual(after['fuel_service'], before['fuel_service'])
        self.assertEqual(after['lane_transit_s'], before['lane_transit_s'])
        self.assertEqual(after['revision'], before['revision'])

    def test_the_next_session_reads_it_and_other_conditions_do_not(self):
        self.practice()
        fresh = plc.PitLossCalibrator(self.path)
        self.assertEqual(self.model(fresh)['stage'], 'full')
        self.assertEqual(self.model(fresh)['samples'][-1]['decision_id'], 'd2')
        self.assertIsNone(fresh.get_summary(TRACK, 'BMW M4 GT3', 'green'))
        self.assertIsNone(fresh.get_summary('monza combined', CAR, 'green'))
        self.assertIsNone(fresh.get_summary(TRACK, CAR, 'caution'))

    def test_the_next_stop_is_scored_against_the_model_before_it(self):
        self.practice()
        self.c.add_pit_sample(pit(20, 13.0, 37.0, 3, race_instance_id='race'))
        error = self.model()['prediction_error']
        self.assertEqual(error['stall_s']['median'], 1.0)     # 予測12.0、実測13.0
        self.assertEqual(error['loss_s']['median'], 2.0)      # 予測27.0、実測29.0

    def test_a_correction_removes_the_sample_and_changes_the_revision(self):
        self.practice()
        before = self.model()['revision']
        done = self.c.invalidate_sample(TRACK, CAR, 'driver: tyres were changed')
        self.assertTrue(done['sample_id'].startswith('practice|0|2|'))
        model = self.model(plc.PitLossCalibrator(self.path))
        self.assertEqual((model['stage'], model['fuel_only_sample_count']), ('service_only', 1))
        self.assertNotEqual(model['revision'], before)
        self.assertIsNone(self.c.invalidate_sample(TRACK, 'BMW M4 GT3', 'x'))

    def test_a_rival_outcome_is_kept_for_the_next_comparison_and_retired_with_its_stop(self):
        self.practice()
        self.c.record_compare_outcome(TRACK, CAR, 'green', {'cust_id': 7, 'calc_id': 'k1', 'predicted': 'own', 'actual': 'rival'}, cust_id=7)
        self.assertIsNone(self.c.record_compare_outcome(
            TRACK, CAR, 'green', {'cust_id': 8, 'calc_id': 'k1'}, cust_id=7))
        self.c._record(TRACK, CAR, 'green')['compare_outcomes'].append({'calc_id': 'legacy'})
        self.c._save()
        restarted = plc.PitLossCalibrator(self.path)
        self.assertIn({'calc_id': 'legacy'}, restarted._record(TRACK, CAR, 'green')['compare_outcomes'])
        self.assertEqual(restarted.get_summary(TRACK, CAR, 'green', cust_id=8)['pit_model']['compare_outcomes'], [])
        self.assertEqual(restarted.get_summary(TRACK, CAR, 'green')['pit_model']['compare_outcomes'], [])

        self.assertEqual(self.model(plc.PitLossCalibrator(self.path))['compare_outcomes'][0]['actual'], 'rival')
        self.c.invalidate_sample(TRACK, CAR, 'x')
        self.assertEqual(self.model()['compare_outcomes'], [])


if __name__ == '__main__':
    unittest.main()
