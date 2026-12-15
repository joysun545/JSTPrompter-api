"""Exact recovery from a two-character cue after a genuine silence."""
import os
import unittest
from unittest.mock import Mock, patch

from server import make_service
from speech.funasr_web_v04310 import FunASRWebService
from speech.paired_resume import PairedController
from test_numeric_paint import Reading, VOICE, LOW


class Session(Reading):
    def __init__(self, case, word='于是', next_row='管理员就能分清', repeat=False, **flags):
        rows = ['今天清点库存，', '仓库堆放整齐，', word+'，', next_row,
                '三类设备的数量。', '请按时间领取物资。']
        if repeat:
            rows.extend(rows[2:4])
        self.model = Mock()
        self.service = FunASRWebService(model_factory=lambda **kw: self.model, **flags)
        case.addCleanup(self.service.close)
        self.sid = self.service.start(rows, alignment_lines=rows, capture={'numericPaintVersion': 1})['id']
        self.session = self.service.sessions[self.sid]
        self.packets = []
        self.read(['今天', '清点', '库存', '仓库', '堆放', '整齐'])
        self.window('', LOW)
        self.window('', LOW)

    def prime(self):
        self.window('于')
        return self.window('是', LOW)


class PairedResumeTests(unittest.TestCase):
    def test_two_commits_and_no_credit_for_preview(self):
        positions = []
        for enabled in (True, False):
            r = Session(self, paired_resume_active=enabled)
            prior = r.prime()
            self.assertTrue(prior['controller']['trusted_match'])
            self.assertEqual(prior['controller']['resume_confirmation_count'], 0)
            preview = r.read(['', '管理员'])
            self.assertEqual(preview['reading_progress']['source'], 'exact_prefix')
            self.assertTrue(preview['controller']['resume_guard'])
            self.assertEqual(preview['display_line_index'], 2)
            commit = r.window('就能分')
            self.assertEqual(commit['controller']['resume_confirmation_count'], 2 if enabled else 1)
            self.assertEqual(commit['display_line_index'], 3 if enabled else 2)
            self.assertEqual(commit['controller']['resume_guard'], not enabled)
            if enabled:
                self.assertEqual(commit['follow_recovery']['cue_policy']['paired_resume_count'], 1)
                self.assertEqual(r.service.audio(r.sid, commit['seq'], VOICE), commit)
            r.read(['清三', '类设', '备的数', '量'])
            positions.append([(p['transcript'], p['reading_cursor'], p['reading_progress']['cursor'])
                              for p in r.packets])
        self.assertEqual(*positions)

    def test_duplicate_number_error_gap_and_weak_audio_are_rejected(self):
        for flags, parts, end, level in [
                ({'repeat': True}, ['管理员'], '就能分', VOICE),
                ({'next_row': '库房内有三十件'}, ['库房内'], '有三十', VOICE),
                ({}, ['管理员'], '就能风', VOICE),
                ({}, ['', '', '管理员'], '就能分', VOICE),
                ({}, ['管理员'], '就能分', LOW)]:
            with self.subTest(options=flags, end=end, parts=parts):
                r = Session(self, **flags)
                r.prime()
                r.read(parts)
                r.window(end, level)
                self.assertEqual(r.session.controller.paired_count, 0)
                self.assertIsNone(r.session.controller.paired_failure)

    def test_pause_and_seek_discard_the_prior_pair(self):
        for seek in (True, False):
            r = Session(self)
            r.prime()
            if seek:
                r.service.seek(r.sid, 2)
            else:
                r.window('', LOW)
                r.window('', LOW)
            r.read(['管理员', '就能分'])
            self.assertEqual(r.session.controller.paired_count, 0)

    def test_optional_failure_falls_back_and_switches(self):
        r = Session(self)
        r.prime()
        with patch.object(PairedController, '_pair', side_effect=ValueError):
            actual = r.read(['管理员', '就能分'])
        self.assertEqual(actual['display_line_index'], 2)
        self.assertEqual(r.session.controller.paired_failure, 'ValueError')
        for key in ('JOYSUN_PAIRED_RESUME', 'JOYSUN_CUE_RHYTHM', 'JOYSUN_PRESENTATION'):
            with patch.dict(os.environ, {key: '0'}, clear=True):
                svc = make_service()
                self.addCleanup(svc.close)
                self.assertFalse(svc.status()['pairedResumeEnabled'])

    def test_guide_can_recover_without_confirming_the_disputed_quantity(self):
        for enabled in (True, False):
            r = Reading(self, paired_resume_active=enabled)
            end = r.read(['剩', '余其', '实箱正', '在运输'])
            self.assertEqual(end['display_line_index'], 2)
            p = r.window('前往')
            self.assertEqual(p['display_line_index'], 3 if enabled else 2)
            self.assertEqual(p['reading_progress']['cursor'], 23)
            self.assertEqual(p['reading_progress']['unconfirmed_numbers'],
                             [dict(line_index=2, start=2, end=4)])
            if enabled:
                self.assertEqual(r.session.controller.diagnostics()['short_row_reason'],
                                 'verified_crossing_after_count')
                self.assertIsNone(r.session.controller.paired_failure)
            self.assertEqual(r.window('北方')['display_line_index'], 3)
            self.assertEqual(r.window('工厂')['display_line_index'], 4)

    def test_spoken_number_or_omission_keeps_the_original_rhythm(self):
        for token in ('十六', '16', '', '负十六', '80', '八十'):
            with self.subTest(token=token):
                on, off = Reading(self), Reading(self, paired_resume_active=False)
                for r in (on, off):
                    r.read(['剩余', token, '箱正', '在运输', '前往', '北方', '工厂'])
                self.assertEqual(on.controls(), off.controls())
                self.assertIsNone(on.session.controller.paired_failure)

    def test_weak_or_stale_next_prefix_cannot_authorize_recovery(self):
        for gap, part, pcm, repeat in [([], '前', VOICE, False), ([''], '前往', VOICE, False),
                                       ([], '前往', LOW, False), ([], '前往', VOICE, True),
                                       ([], '前王', VOICE, False)]:
            with self.subTest(gap=gap, part=part, repeat=repeat, weak=pcm == LOW):
                r = Reading(self, repeat=repeat)
                r.read(['剩', '余其', '实箱正', '在运输']+gap)
                r.window(part, pcm)
                diag = r.session.controller.diagnostics()
                self.assertNotEqual(diag['short_row_reason'], 'verified_crossing_after_count')
                self.assertIsNone(diag['paired_resume_failure'])
