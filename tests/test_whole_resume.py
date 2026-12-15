"""P9: proof for a whole short row followed by two voiced windows."""
import unittest

from test_numeric_paint import LOW, VOICE
from test_paired_resume import Session


class WholeResumeTests(unittest.TestCase):
    def test_whole_row_and_two_voiced_windows_recover_without_changing_paint(self):
        readings = []
        for enabled in (True, False):
            r = Session(self)
            ctrl = r.session.controller
            ctrl.whole_resume_active = enabled
            prior = r.window('于是')
            self.assertEqual(prior['controller']['resume_confirmation_count'], 0)
            for part in ('', '管'):
                p = r.window(part)
                self.assertEqual(p['display_line_index'], 2)
                self.assertTrue(p['controller']['resume_guard'])
                self.assertFalse(p['reading_advanced'])
            joint = r.window('理员就')
            self.assertEqual(joint['reading_progress']['raw_char_count'], 4)
            self.assertEqual(joint['display_line_index'], 3 if enabled else 2)
            self.assertEqual(joint['controller']['resume_confirmation_count'], 2 if enabled else 1)
            self.assertEqual(ctrl.whole_resume_count, int(enabled))
            if enabled:
                self.assertEqual(joint['follow_recovery']['cue_policy']['whole_resume_count'], 1)
            self.assertEqual(joint, r.service.audio(r.sid, joint['seq'], VOICE))
            self.assertEqual(r.window('能分')['display_line_index'], 3)
            self.assertEqual(r.window('清三')['display_line_index'], 4)
            self.assertEqual(ctrl.whole_resume_count, int(enabled))
            self.assertIsNone(ctrl.paired_failure)
            readings.append([(p['transcript'], p['reading_cursor'], p['reading_progress']['cursor'])
                             for p in r.packets])
        self.assertEqual(*readings)

    def test_other_phrases_and_split_points(self):
        for first, second in [('客', '户可以'), ('客户', '可以')]:
            with self.subTest(first=first):
                r = Session(self, word='随后', next_row='客户可以查询结果')
                result = r.read(['随后', first, second])
                self.assertEqual(result['display_line_index'], 3)
                self.assertEqual(r.session.controller.whole_resume_count, 1)

    def test_ambiguous_incomplete_and_unvoiced_prefixes_do_not_release_guard(self):
        for options, parts, weak in [
                ({'repeat': True}, ['于是', '', '管', '理员就'], None),
                ({'next_row': '仓库堆放新品时'}, ['于是', '仓', '库堆放'], None),
                ({'next_row': '标号二十件货物'}, ['于是', '标', '号二十'], None),
                ({'next_row': '管理员就可以核对物资'}, ['于是', '管', '理员就'], None),
                ({}, ['于', '是', '管', '理员就'], None),
                ({}, ['于是', '管理员就'], None),
                ({}, ['于是', '管', '理员'], None),
                ({}, ['于是', '管理员', '就'], None),
                ({}, ['于是', '', '', '管', '理员就'], None),
                ({}, ['于是', '管', '', '理员就'], None),
                ({}, ['于是', '管', '里员就'], None),
                ({}, ['于是', '', '管', '理员就'], 2),
                ({}, ['于是', '', '管', '理员就'], 3)]:
            with self.subTest(parts=parts, options=options, weak=weak):
                r = Session(self, **options)
                for j, part in enumerate(parts):
                    result = r.window(part, LOW if j == weak else VOICE)
                self.assertEqual(r.session.controller.whole_resume_count, 0)
                self.assertIsNone(r.session.controller.paired_failure)
                self.assertEqual(result['display_line_index'], 2)

    def test_seek_or_new_pause_invalidates_previous_window(self):
        for seek in (False, True):
            r = Session(self)
            r.read(['于是', '', '管'])
            if seek:
                r.service.seek(r.sid, 2)
            else:
                r.window('', LOW)
                r.window('', LOW)
            r.window('理员就')
            self.assertEqual(r.session.controller.whole_resume_count, 0)
            self.assertIsNone(r.session.controller.paired_failure)
