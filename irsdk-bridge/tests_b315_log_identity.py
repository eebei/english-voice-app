#!/usr/bin/env python3
"""Build 315 log identification: field log names and headers say which race they hold, races are not
mixed in one file, unknown series names are not invented, and pruning keeps the newest runs."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import field_snapshot as fs  # noqa: E402

INFO = {'track_display': 'Autodromo Nazionale Monza', 'track_layout': 'Grand Prix', 'series_id': 447,
        'sub_session_id': 90555759, 'event_type': 'Race', 'player_name': 'Someone Private'}


def snap(race, num, seq):
    return {'type': 'field_snapshot', 'epoch': 'epoch-a', 'race_instance_id': race, 'session_num': num, 'seq': seq, 'cars': []}


class Identity(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def record(self, steps, stamp='20261203-192400'):
        rec = fs.FieldRecorder(self.dir, stamp)
        for item in steps:
            if isinstance(item, dict) and item.get('type') == 'field_snapshot':
                rec.put(item, periodic=False)
                rec.flush_wait()
            else:
                rec.set_identity(item)
        rec.close()
        return sorted(os.listdir(self.dir), key=fs._run_order)

    def test_name_and_header_identify_the_race(self):
        names = self.record([fs.log_identity(INFO, 'Build315'), snap('sub:90555759', 2, 1)])
        self.assertEqual(names, ['OMORAY-field-20261203-192400-Autodromo_Nazionale_Monza_Grand_Prix-series447-sub90555759-s2-p01.jsonl'])
        header = fs.parse_log(os.path.join(self.dir, names[0]))['header']
        self.assertEqual((header['identity']['series_id'], header['race_instance_id'], header['session_num']), (447, 'sub:90555759', 2))
        self.assertIsNone(header['series_name'])
        self.assertEqual(header['series_name_source'], 'not_provided_by_sdk')
        self.assertEqual(header['identity']['build'], 'Build315')
        self.assertNotIn('Someone Private', json.dumps(header))
        self.assertEqual(header['debug_log'], 'OMORAY-bridge-debug-20261203-192400.log')
        self.assertEqual(header['process_epoch'], 'epoch-a')

    def test_sessions_and_races_get_separate_files(self):
        identity = fs.log_identity(INFO, 'B')
        names = self.record([snap(None, 0, 1), identity, snap('sub:1', 0, 2), snap('sub:1', 2, 3),
                             snap('sub:2', 2, 4), snap('sub:2', 2, 5)])
        self.assertEqual(len(names), 4, names)
        self.assertEqual(names[0], 'OMORAY-field-20261203-192400-p01.jsonl', 'unidentified data stays unlabelled')
        for name, race, num, seqs in zip(names[1:], ('sub1', 'sub1', 'sub2'), (0, 2, 2), ([2], [3], [4, 5])):
            self.assertIn('-%s-s%d-' % (race, num), name)
            self.assertEqual([s['seq'] for s in fs.parse_log(os.path.join(self.dir, name))['snapshots']], seqs)

    def test_export_lists_the_field_logs_of_the_same_run(self):
        main = open(os.path.join(HERE, '..', 'desktop', 'main.js'), encoding='utf-8').read()
        start = main.index('function fieldRunSection')
        body = main[start:main.index('function fieldLogStamp', start)]
        for name in ('OMORAY-field-20261203-192400-Aragon-series1-sub2-s0-p01.jsonl', 'OMORAY-field-20261202-100000-p01.jsonl'):
            open(os.path.join(self.dir, name), 'w').close()
        script = "const fs=require('fs');" + body + 'process.stdout.write(fieldRunSection(%s,"20261203-192400"))' % json.dumps(self.dir)
        out = subprocess.check_output(['node', '-e', script], text=True)
        self.assertIn('field logs of this run=1', out)
        self.assertIn('sub2-s0-p01', out)
        self.assertNotIn('20261202', out)

    def test_windows_unsafe_and_long_names_are_normalised(self):
        label = fs.identity_label({'track': 'A<:>"/\\|?* ' + 'x' * 200, 'series_id': -1}, 'fallback:ab/cd', 1)
        self.assertLessEqual(len(label), fs.LABEL_MAX)
        self.assertIsNone(fs._BAD_NAME.search(label))
        self.assertIn('-seriesNA-', label)
        self.assertEqual(fs.identity_label(None, 'sub:1', 1), '')
        self.assertEqual(fs.identity_label({'track': None}, 'sub:1', 1), '')

    def test_pruning_keeps_the_newest_runs_whatever_the_track_name(self):
        old = 'OMORAY-field-20261101-100000-Zandvoort-series1-sub1-s0-p01.jsonl'
        mid = 'OMORAY-field-20261102-100000-p01.jsonl'
        new = ['OMORAY-field-20261103-100000-Aragon-series1-sub2-s0-p%02d.jsonl' % n for n in (2, 10)]
        for name in [old, mid] + new:
            open(os.path.join(self.dir, name), 'w').close()
        rec = fs.FieldRecorder(self.dir, '20261104-100000', keep_runs=2)
        rec.close()
        self.assertEqual(sorted(os.listdir(self.dir), key=fs._run_order), new)
        # 同じ起動の中では、名前の付く前の p01 が付いた後の p02 より古い。
        for name in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, name))
        same = ['OMORAY-field-20261105-100000-p01.jsonl', 'OMORAY-field-20261105-100000-Aragon-series1-sub2-s0-p02.jsonl']
        for name in same:
            open(os.path.join(self.dir, name), 'w').close()
        fs.FieldRecorder(self.dir, '20261106-100000', keep_runs=1).close()
        self.assertEqual(os.listdir(self.dir), same[1:])


if __name__ == '__main__':
    unittest.main()
