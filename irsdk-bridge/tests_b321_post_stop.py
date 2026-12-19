import unittest
import endurance_fuel
import plan_fuel_authority as authority


def run(fuel, crossings, *, pit_completed=True, plan=None, lap=30, capacity=104.0):
    ep = endurance_fuel.evaluate(fuel_level_l=fuel, avg_fuel_per_lap_l=3.0,
                                 crossings_to_finish=crossings, effective_capacity_l=capacity)
    return authority.evaluate({'band': 'critical'}, plan, current_lap=lap, fuel_level_l=fuel,
                              avg_fuel_per_lap_l=3.0, effective_capacity_l=capacity,
                              endurance_plan=ep, pit_completed=pit_completed)


def selected(target):
    return {'available': True, 'selected_plan': 'A',
            'plan_a': {'available': True, 'target_lap': target, 'add_fuel_l': 80.0,
                       'fuel_at_stop_l': 3.0, 'remaining_crossings_after_stop': 20}}


class PostStopTotalShortfall(unittest.TestCase):
    def test_one_remaining_stop_right_after_refuel_is_not_box_now(self):
        v = run(100.0, 60)
        self.assertFalse(v['allow_p0_pit_now'])
        self.assertEqual(v['suppression_reason'], 'post_stop_total_is_not_pit_now')

    def test_used_up_plan_window_is_not_box_now(self):
        self.assertFalse(run(100.0, 60, plan=selected(29))['allow_p0_pit_now'])

    def test_before_first_stop_is_unchanged(self):
        self.assertTrue(run(100.0, 60, pit_completed=False)['allow_p0_pit_now'])

    def test_low_tank_still_warns(self):
        self.assertTrue(run(5.0, 60)['allow_p0_pit_now'])

    def test_future_window_that_cannot_be_reached_still_warns(self):
        v = run(40.0, 40, plan=selected(50))   # one stop left: not the multi-stop path
        self.assertTrue(v['allow_p0_pit_now'])
        self.assertEqual(v['override_reason'], 'cannot_reach_selected_pit_window')


if __name__ == '__main__':
    unittest.main()
