#!/usr/bin/env python3
"""Build 316 GAP：10/7/3秒、GTP 6/2秒、秒数は相対秒差だけ、6秒コールは共通60秒枠で落とさない。外部通信0。"""
import os
import sys
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bridge as b  # noqa: E402
from gap_call_policy import InformationalGapBudget, MulticlassApproachLatch  # noqa: E402


def row(idx, gap, source='sdk_est_time', eta=None):
    return {'car_idx': idx, 'gap': gap, 'source': source, 'eta': eta}


class Stages(unittest.TestCase):
    def test_same_class_keeps_10_7_3_and_has_no_1_5_stage(self):
        self.assertEqual([b._catchup_stage_of(g) for g in (10.1, 10.0, 7.0, 3.0, 1.5, 0.4)], [0, 1, 2, 3, 3, 3])

    def test_faster_class_is_fixed_at_6_and_2(self):
        self.assertEqual((b.MC_PREPARE_SEC, b.MC_IMMINENT_SEC), (6.0, 2.0))
        self.assertIsNone(b._multiclass_due('GTP', [row(1, 6.1)], {}))
        self.assertEqual(b._multiclass_due('GTP', [row(1, 6.0)], {})[1], 1)
        self.assertEqual(b._multiclass_due('GTP', [row(1, 2.1)], {})[1], 1)
        self.assertEqual(b._multiclass_due('GTP', [row(1, 2.0)], {})[1], 2)

    def test_a_fast_approach_that_jumps_to_2_goes_straight_to_stage_2(self):
        self.assertEqual(b._multiclass_due('GTP', [row(1, 1.4)], {})[1], 2)

    def test_a_reported_front_car_does_not_hide_the_next_car(self):
        due = b._multiclass_due('GTP', [row(1, 2.0, eta=1.0), row(2, 5.5, eta=9.0)], {('GTP', 1): 2})
        self.assertEqual((due[0]['car_idx'], due[1]), (2, 1))

    def test_a_distance_estimate_never_decides_the_2_second_stage(self):
        self.assertEqual(b._multiclass_due('GTP', [row(1, 2.0, 'distance_estimate')], {})[1], 1)
        self.assertIsNone(b._multiclass_due('GTP', [row(1, 2.0, 'distance_estimate')], {('GTP', 1): 1}))

    def test_message_without_a_number(self):
        self.assertEqual(b._mc_message_en('GTP', None, [5.0], 'single', [1], 1), 'GTP closing from behind.')


class Delivery(unittest.TestCase):
    def setUp(self):
        self.saved = (b._gap_radio_budget, b._mc_approach_latch, dict(b._mc_delivery_context), dict(b._gate_state),
                      b._gate_active, b._gate_window_ok, b.connected_clients, b.loop)
        b._gap_radio_budget = InformationalGapBudget()
        b._gap_radio_budget.ensure_scope(('r', 1))
        b._mc_approach_latch = MulticlassApproachLatch()
        b._mc_approach_latch.ensure_scope(('r', 1))
        b._mc_delivery_context.clear()
        b._gate_state.update(pending=None, since=0)
        b._gate_active, b._gate_window_ok, b.connected_clients, b.loop = False, True, {'t'}, object()
        self.now = 100.0
        self.patches = [patch.object(b.time, 'time', side_effect=lambda: self.now),
                        patch.object(b, '_activity_allows_broadcast', return_value=True),
                        patch.object(b, 'director_gate', return_value=True),
                        patch.object(b.asyncio, 'run_coroutine_threadsafe', side_effect=lambda c, l: c.close())]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        (b._gap_radio_budget, b._mc_approach_latch, ctx, gate, b._gate_active, b._gate_window_ok,
         b.connected_clients, b.loop) = self.saved
        b._mc_delivery_context.clear()
        b._mc_delivery_context.update(ctx)
        b._gate_state.clear()
        b._gate_state.update(gate)

    def call(self, idx=9, delta=5.6, pack=(9,), source='sdk_est_time'):
        b._mc_delivery_context[('GTP', idx)] = {'gap': 5.6, 'approaching': True, 'source': source}
        return b._bind_gap_radio({'type': 'radio', 'trigger': 'multiclass', 'stage': 1, 'class_name': 'GTP',
                                  'target_car_idx': idx, 'delta': delta, 'pack_car_idxs': list(pack)})

    def test_the_6_second_call_is_not_silenced_by_the_60_second_budget(self):
        trend = b._bind_gap_radio({'type': 'radio', 'trigger': 'gap_trend'})
        self.assertEqual(b.broadcast(trend), b.BROADCAST_DISPATCHED)
        self.now = 105.0
        self.assertEqual(b.broadcast(self.call()), b.BROADCAST_DISPATCHED)
        self.now = 110.0
        self.assertEqual(b.broadcast(b._bind_gap_radio({'type': 'radio', 'trigger': 'gap_trend'})), b.BROADCAST_DROPPED)

    def test_cars_counted_in_one_call_are_not_announced_again_for_preparation(self):
        b.broadcast(self.call(pack=(9, 10)))
        self.assertEqual(b._mc_approach_latch.stages, {('GTP', 9): 1, ('GTP', 10): 1})

    def test_a_numberless_notice_is_delivered_and_a_number_needs_the_relative_value(self):
        self.assertEqual(b.broadcast(self.call(delta=None, source='distance_estimate')), b.BROADCAST_DISPATCHED)
        self.assertEqual(b.broadcast(self.call(idx=11, delta=5.6, source='distance_estimate')), b.BROADCAST_DROPPED)


class CompareLine(unittest.TestCase):
    def test_the_compare_rows_carry_the_same_value_or_nothing(self):
        got = b._gap_check_event({2: {'car_idx': 4, 'signed_gap_s': -1.84}, 4: {'car_idx': 7, 'signed_gap_s': None}}, 3,
                                 {4: '12', 7: '7', 9: '3'}, {('GTP', 9): {'gap': 4.0, 'source': 'distance_estimate'}},
                                 session_num=2, session_time=100.5, frame=77)
        self.assertEqual([(r['side'], r['car_number'], r['gap_s']) for r in got['rows']],
                         [('ahead', '12', 1.84), ('behind', '7', None), ('faster_behind', '3', None)])


if __name__ == '__main__':
    unittest.main()
