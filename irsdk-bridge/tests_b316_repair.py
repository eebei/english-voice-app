#!/usr/bin/env python3
"""316 差戻し修復：実director_gate／director_commit と、ピット訂正の採点し直し。外部通信0。"""
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bridge as b  # noqa: E402
import pit_loss_calibrator as plc  # noqa: E402
from gap_call_policy import InformationalGapBudget, MulticlassApproachLatch  # noqa: E402
from tests_b316_pit import pit, normals, TRACK, CAR  # noqa: E402


class RealDirector(unittest.TestCase):
    def setUp(self):
        self.saved = (b._gap_radio_budget, b._mc_approach_latch, dict(b._mc_delivery_context), dict(b._gate_state),
                      b._gate_active, b._gate_window_ok, b.connected_clients, b.loop, dict(b._director))
        b._gap_radio_budget = InformationalGapBudget()
        b._gap_radio_budget.ensure_scope(('r', 1))
        b._mc_approach_latch = MulticlassApproachLatch()
        b._mc_approach_latch.ensure_scope(('r', 1))
        b._gate_active, b._gate_window_ok, b.connected_clients, b.loop = False, True, {'t'}, object()
        b._director.update(last_by_prio={}, recent=[], quiet_until=0.0)
        self.now = 1000.0
        self.patches = [patch.object(b.time, 'time', side_effect=lambda: self.now),
                        patch.object(b, '_activity_allows_broadcast', return_value=True),
                        patch.object(b.asyncio, 'run_coroutine_threadsafe', side_effect=lambda c, l: c.close())]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        (b._gap_radio_budget, b._mc_approach_latch, ctx, gate, b._gate_active, b._gate_window_ok,
         b.connected_clients, b.loop, director) = self.saved
        b._mc_delivery_context.clear()
        b._mc_delivery_context.update(ctx)
        b._gate_state.clear()
        b._gate_state.update(gate)
        b._director.clear()
        b._director.update(director)

    def send(self, idx, stage, gap=5.6):
        b._mc_delivery_context[('GTP', idx)] = {'gap': gap, 'approaching': True, 'source': 'sdk_est_time'}
        event = b._bind_gap_radio({'type': 'radio', 'trigger': 'multiclass', 'stage': stage, 'class_name': 'GTP',
                                   'target_car_idx': idx, 'delta': gap, 'pack_car_idxs': [idx]})
        result = b.broadcast(event)
        if result == b.BROADCAST_DISPATCHED:
            b.director_commit(event['prio'], 'multiclass')
        return result

    def test_a_queue_of_faster_cars_gets_every_6_second_call(self):
        got = []
        for n, idx in enumerate((1, 2, 3, 4)):
            self.now = 1000.0 + n * 15
            got.append(self.send(idx, 1))
        self.assertEqual(got, [b.BROADCAST_DISPATCHED] * 4)

    def test_the_next_car_is_not_ducked_by_a_3_second_call(self):
        self.assertEqual(self.send(4, 2, 2.9), b.BROADCAST_DISPATCHED)
        self.now = 1001.0
        self.assertEqual(self.send(5, 1), b.BROADCAST_DISPATCHED)

    def test_the_6_second_calls_do_not_spend_the_information_budget(self):
        for n, idx in enumerate((1, 2, 3)):
            self.now = 1000.0 + n * 15
            self.send(idx, 1)
        self.now = 1045.0
        self.assertEqual([r for r in b._director['recent'] if r[1] == 4], [])
        self.assertTrue(b._director_allows('position_up', 4, self.now)[0])


class Correction(unittest.TestCase):
    def setUp(self):
        self.c = plc.PitLossCalibrator(os.path.join(tempfile.mkdtemp(), 'p.json'))
        self.c.add_pit_sample(pit(10, 8, 31, 1))
        normals(self.c)
        self.c.add_pit_sample(pit(30, 20, 43, 2))
        self.c.add_pit_sample(pit(20, 12, 35, 3))

    def sample(self, seq):
        return [s for s in self.c._record(TRACK, CAR, 'green')['pit_samples'] if s['driver_pit_sequence'] == seq][0]

    def test_predictions_scored_with_a_removed_record_are_rescored(self):
        self.assertIsNotNone(self.sample(3)['prediction'])
        self.c.record_compare_outcome(TRACK, CAR, 'green', {'cust_id': 7, 'calc_id': 'x', 'predicted': 'own', 'actual': 'own'}, cust_id=7)
        self.c.invalidate_sample(TRACK, CAR, 'tyres', self.sample(2)['sample_id'])
        model = self.c.get_summary(TRACK, CAR, 'green', cust_id=7)['pit_model']
        self.assertIsNone(self.sample(3)['prediction'])     # 残り1件では採点できる元モデルが無い
        self.assertEqual(model['prediction_error'], {'stall_s': None, 'loss_s': None})
        self.assertEqual(model['compare_outcomes'], [])

    def test_saying_the_same_correction_twice_keeps_the_older_records(self):
        first = self.c.invalidate_sample(TRACK, CAR, 'driver')
        second = self.c.invalidate_sample(TRACK, CAR, 'driver')
        self.assertEqual((first['already'], second['already'], first['sample_id']), (False, True, second['sample_id']))
        self.assertEqual([bool(self.sample(n).get('invalidated')) for n in (1, 2, 3)], [False, False, True])

    def test_a_correction_after_the_flag_changed_also_drops_comparisons_saved_under_other_flags(self):
        for flag in ('green', 'yellow', 'unknown'):
            self.c.record_compare_outcome(TRACK, CAR, flag, {'cust_id': 7, 'calc_id': flag, 'predicted': 'own', 'actual': 'own'}, cust_id=7)
        self.c.record_compare_outcome('Other', CAR, 'yellow', {'cust_id': 7, 'calc_id': 'other', 'predicted': 'own', 'actual': 'own'}, cust_id=7)
        self.c.invalidate_sample(TRACK, CAR, 'driver')
        for flag in ('green', 'yellow', 'unknown'):
            self.assertEqual(self.c.get_summary(TRACK, CAR, flag, cust_id=7)['pit_model']['compare_outcomes'], [])
        self.assertEqual(len(self.c.get_summary('Other', CAR, 'yellow', cust_id=7)['pit_model']['compare_outcomes']), 1)


if __name__ == '__main__':
    unittest.main()
