#!/usr/bin/env python3
"""Build 315: every Driver utterance is linked to its reply, candidates are extracted, and nothing is judged
automatically."""
import unittest

import conversation_review as review


def line(clock, tag, body):
    return '[%s][main] [bridge] [%s] CONVO [%s] %s' % (clock, clock, tag, body)


def user(clock, text):
    return line(clock, 'USER', text)


def said(clock, uid, text, outcome='completed', kind='reply'):
    return line(clock, 'UTTERANCE_FINAL', 'uid=%s outcome=%s kind=%s turn=- tts_text="%s" overlay_text="" reason=none' % (uid, outcome, kind, text))


def kinds(turn):
    return sorted(c['kind'] for c in turn['candidates'])


class Review(unittest.TestCase):
    def test_reply_is_the_reply_audio_not_automatic_radio(self):
        r = review.review([user('10:00:00', '燃料は足りる？'), line('10:00:01', 'LunaJP', '左に車。'),
                           said('10:00:01', 'u1', '左に車。', kind='side_by_side'), said('10:00:02', 'u2', 'あと3周分ある。')])
        turn = r['turns'][0]
        self.assertEqual([a['text'] for a in turn['answers']], ['あと3周分ある。'])
        self.assertEqual(kinds(turn), [])
        self.assertIsNone(r['turns'][0].get('verdict'))

    def test_radio_alone_does_not_count_as_an_answer(self):
        r = review.review([user('10:00:00', '燃料は足りる？'), said('10:00:30', 'u1', '左に車。', kind='side_by_side')])
        self.assertEqual(kinds(r['turns'][0]), ['unanswered'])

    def test_a_much_later_reply_is_not_attached(self):
        r = review.review([user('10:00:00', '燃料は足りる？'), said('10:05:00', 'u1', 'あと3周分ある。')])
        self.assertEqual(kinds(r['turns'][0]), ['unanswered'])
        self.assertEqual(r['turns'][0]['answers'], [])

    def test_candidates(self):
        r = review.review([
            user('10:00:00', '決勝は何分かわかる？'), said('10:00:01', 'u1', '了解。'),
            user('10:00:20', '違う、決勝は何分かわかる？'), said('10:00:21', 'u2', '今は周回レースで観測中。', outcome='audible_interrupted'),
            user('10:01:00', 'タイヤの温度はどう？'), line('10:01:01', 'TELEMETRY_TRUTH_GATE', 'blocked LLM vehicle-state claim: x'),
            said('10:01:02', 'u3', '今は周回レースで観測中。')])
        self.assertEqual(kinds(r['turns'][0]), ['intent_mismatch'])
        self.assertEqual(kinds(r['turns'][1]), ['contradiction', 'interruption', 'repeated_question'])
        self.assertEqual(kinds(r['turns'][2]), ['discarded_reply', 'repeated_reply'])
        self.assertTrue(all(c['verdict'] is None for t in r['turns'] for c in t['candidates']))
        self.assertEqual(r['summary']['judgement'], 'automatic_candidates_only')

    def test_retries_of_one_utterance_are_one_candidate(self):
        tags = [line('10:00:0%d' % n, 'FAILURE_REPLY', '{"failure_id":"f%d","cause":"discarded","reply":null}' % n) for n in (1, 2)]
        turn = review.review([user('10:00:00', '燃料どう？')] + tags)['turns'][0]
        self.assertEqual(kinds(turn), ['failure_reply', 'unanswered'])
        self.assertIn('2件', turn['candidates'][1]['why'])

    def test_the_later_playback_outcome_wins_and_duplicated_lines_count_once(self):
        spoken = said('10:00:01', 'u1', 'あと3周分ある。', outcome='spoken')
        r = review.review([user('10:00:00', '燃料どう？'), user('10:00:00', '燃料どう？'), spoken, spoken,
                           said('10:00:06', 'u1', 'あと3周分ある。')])
        self.assertEqual(r['summary']['driver_turns'], 1)
        self.assertEqual([(a['text'], a['outcome']) for a in r['turns'][0]['answers']], [('あと3周分ある。', 'completed')])
        self.assertEqual(kinds(r['turns'][0]), [])
        self.assertIn('人の判定', review.markdown(r, 'x.log'))


if __name__ == '__main__':
    unittest.main()
