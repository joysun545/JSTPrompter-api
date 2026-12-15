"""Regression tests for P7's independent prefix and predictive turn pacing."""
import os
import unittest
from unittest.mock import patch

from server import make_service
from speech.cue_rhythm import RhythmicCueController
from test_numeric_paint import Reading


class CueRhythmTests(unittest.TestCase):
    def test_recover_one_row_without_changing_alignment(self):
        positions = []
        for enabled in (True, False):
            r = Reading(self, middle=['通过一机一码', '核设备BOM物料清单'],
                        cue_rhythm_active=enabled)
            before = r.read(['通过', '宜机', '已码核', '设备', 'BO'])
            self.assertEqual(before['display_line_index'], 2)
            p = r.window('m五')
            self.assertEqual(p['display_line_index'], 3 if enabled else 2)
            positions.append((p['reading_cursor'], p['transcript']))
            if enabled:
                self.assertEqual(r.session.controller.diagnostics()['short_row_reason'],
                                 'independent_next_prefix')
                self.assertEqual(r.window('')['display_line_index'], 3)
        self.assertEqual(positions[0], positions[1])

    def test_partial_acronym_duplicate_and_legacy_clients(self):
        for target, protocol in [('核设备BOMX清单', 1), ('核设备BOM核设备BOM', 1),
                                 ('核设备BOM清单', None), ('核设备BOM清单', True)]:
            with self.subTest(target=target, protocol=protocol):
                r = Reading(self, middle=['通过一机一码', target], protocol=protocol)
                r.read(['通过', '宜机', '已码核', '设备', 'BO', 'm五'])
                self.assertNotEqual(r.session.controller.diagnostics()['short_row_reason'],
                                    'independent_next_prefix')

    def test_no_recovery_across_a_missing_window(self):
        r = Reading(self, middle=['通过一机一码', '核设备BOM物料清单'])
        r.read(['通过', '宜机', '已码核', '设备', 'BO', '', 'm五'])
        self.assertNotEqual(r.session.controller.diagnostics()['short_row_reason'],
                            'independent_next_prefix')

    def test_prediction_never_holds_a_completed_row_or_stale_input(self):
        c = RhythmicCueController(['先读这一句话', '后读这一句话', '最后一句话'],
                                  catchup_interval_sec=.60)
        c._last_switch_time = 1
        ctx = dict(line=1, pos=c.ends[1]-1, fresh=True, trusted=True,
                   speech_active=True, resume_guard=False)
        self.assertTrue(c._cadence_should_hold(1.60, True, **ctx))
        for changed in (dict(pos=c.ends[1]), dict(fresh=False), dict(trusted=False),
                        dict(speech_active=False), dict(resume_guard=True)):
            self.assertFalse(c._cadence_should_hold(1.60, True, **{**ctx, **changed}))
        self.assertFalse(c._cadence_should_hold(2, True, **ctx))
        c.reset_reading_policy('pause')
        self.assertFalse(c._cadence_should_hold(1.60, True, **ctx))
        self.assertEqual(c.diagnostics()['cadence_hold_count'], 1)

    def test_switch(self):
        with patch.dict(os.environ, {'JOYSUN_CUE_RHYTHM': '0'}):
            svc = make_service()
            self.addCleanup(svc.close)
            self.assertFalse(svc.status()['cueRhythmEnabled'])
