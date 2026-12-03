#!/usr/bin/env python3
"""Build 315: pit settings are sent only for an approved request of the current race, and only a matching
readback counts as success. The Windows broadcast itself is not exercised here."""
import unittest

import pit_command as pc

REQ = {'cmd': 'pit_setting', 'command_id': 'a', 'approved': True, 'action': 'set_fuel', 'litres': 24,
       'race_instance_id': 'sub:1', 'session_num': 2}
NOW = {'race_instance_id': 'sub:1', 'session_num': 2}


class Runner(unittest.TestCase):
    def make(self, ok=True):
        sent = []
        return pc.PitCommandRunner(lambda c, v: sent.append((c, v)) or ok), sent

    def test_confirmed_only_by_matching_readback(self):
        run, sent = self.make()
        run.submit(REQ, 0.0)
        self.assertEqual(run.step(0.1, flags=0, fuel=0.0, **NOW), [])
        self.assertEqual(sent, [(pc.CMD_FUEL, 24)])
        self.assertEqual(run.step(0.2, flags=pc.FUEL_FLAG, fuel=10.0, **NOW), [])
        out = run.step(0.3, flags=pc.FUEL_FLAG, fuel=24.0, **NOW)
        self.assertEqual((out[0]['outcome'], out[0]['readback']), ('confirmed', {'flags': 16, 'fuel_l': 24.0}))
        self.assertEqual(sent, [(pc.CMD_FUEL, 24)])

    def test_no_matching_readback_is_not_success(self):
        run, _ = self.make()
        run.submit(REQ, 0.0)
        run.step(0.1, flags=0, fuel=0.0, **NOW)
        out = run.step(0.1 + pc.READBACK_TIMEOUT_S, flags=0, fuel=0.0, **NOW)
        self.assertEqual((out[0]['outcome'], out[0]['reason']), ('mismatch', 'readback_timeout'))

    def test_rejections_send_nothing(self):
        for change, received, reason in (
                ({'approved': 'yes'}, 0.0, 'not_approved'), ({'action': 'repair'}, 0.0, 'unknown_action'),
                ({'litres': 0}, 0.0, 'fuel_out_of_range'), ({'litres': 201}, 0.0, 'fuel_out_of_range'),
                ({'litres': True}, 0.0, 'fuel_out_of_range'), ({'race_instance_id': 'sub:9'}, 0.0, 'other_race_or_session'),
                ({'session_num': 1}, 0.0, 'other_race_or_session'), ({}, -pc.REQUEST_TTL_S, 'expired'),
                ({'command_id': ''}, 0.0, 'duplicate_or_missing_id')):
            run, sent = self.make()
            run.submit(dict(REQ, **change), received)
            out = run.step(1.0, flags=0, fuel=0.0, **NOW)
            self.assertEqual((out[0]['outcome'], out[0]['reason'], sent), ('rejected', reason, []), change)

    def test_a_repeated_id_is_not_sent_twice(self):
        run, sent = self.make()
        run.submit(REQ, 0.0)
        run.step(0.1, flags=0, fuel=0.0, **NOW)
        run.step(0.2, flags=pc.FUEL_FLAG, fuel=24.0, **NOW)
        run.submit(REQ, 0.3)
        self.assertEqual(run.step(0.4, flags=0, fuel=0.0, **NOW)[0]['reason'], 'duplicate_or_missing_id')
        self.assertEqual(len(sent), 1)

    def test_unsupported_and_failed_send_and_race_change(self):
        run = pc.PitCommandRunner(None)
        run.submit(REQ, 0.0)
        self.assertEqual(run.step(0.1, flags=0, fuel=0.0, **NOW)[0]['outcome'], 'unsupported')
        run, _ = self.make(ok=False)
        run.submit(REQ, 0.0)
        self.assertEqual(run.step(0.1, flags=0, fuel=0.0, **NOW)[0]['outcome'], 'send_failed')
        run, _ = self.make()
        run.submit(REQ, 0.0)
        run.step(0.1, flags=0, fuel=0.0, **NOW)
        out = run.step(0.2, race_instance_id='sub:2', session_num=2, flags=pc.FUEL_FLAG, fuel=24.0)
        self.assertEqual(out[0]['outcome'], 'unconfirmed')

    def test_tyres(self):
        self.assertEqual([c for c, _ in pc.messages_for('tyres_on')], [3, 4, 5, 6])
        self.assertFalse(pc.readback_matches('tyres_on', None, 0x07, 0))
        self.assertTrue(pc.readback_matches('tyres_on', None, 0x1F, 0))
        self.assertTrue(pc.readback_matches('tyres_off', None, 0x10, 0))
        self.assertFalse(pc.readback_matches('clear_fuel', None, 0x10, 0))
        self.assertFalse(pc.readback_matches('clear_fuel', None, None, 0))

    def test_the_result_reaches_the_driver_even_out_of_the_car(self):
        import bridge
        original = bridge._driver_activity
        try:
            bridge._driver_activity = None
            self.assertTrue(bridge._activity_allows_broadcast({'type': 'pit_setting_result'}))
            self.assertTrue(bridge.director_gate({'type': 'pit_setting_result'}))
        finally:
            bridge._driver_activity = original

    def test_bridge_wires_the_runner(self):
        import os
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'bridge.py'), encoding='utf-8') as handle:
            src = handle.read()
        self.assertIn("elif cmd == 'pit_setting':\n                    _pit_command_runner.submit(msg, time.time())", src)
        self.assertIn("flags=reader.read_int('PitSvFlags'), fuel=reader.read_float('PitSvFuel')", src)


if __name__ == '__main__':
    unittest.main()
