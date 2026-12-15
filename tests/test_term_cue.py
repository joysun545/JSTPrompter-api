"""P9. A split acronym can confirm the next row without validating a number."""
import unittest
from unittest.mock import Mock, patch

from speech.funasr_web_v04310 import FunASRWebService
from test_term_paint import END, INTRO, LOW, PREFIX, VOICE, Reading


class Session(Reading):
    def __init__(self, case, *, identity='采用一物一码，', row='按产品ERP物料明细，',
                 repeat=False, active=True):
        self.model = Mock()
        self.service = FunASRWebService(model_factory=lambda **kw: self.model)
        case.addCleanup(self.service.close)
        rows = PREFIX+[identity, row]+END+([row] if repeat else [])
        self.sid = self.service.start(rows, alignment_lines=rows, capture={'numericPaintVersion': 1})['id']
        self.session = self.service.sessions[self.sid]
        self.packets = []
        self.session.controller.term_cue_active = active
        self.send(*INTRO, '系统', '采用', '宜物', '已码', '按', '产品')

    def finish_prefix(self):
        return self.send('ER', 'p无料')

    def motion(self):
        return [(p['reading_cursor'], p['reading_progress']['cursor'], p['display_line_index'])
                for p in self.packets]


class TermCueTests(unittest.TestCase):
    def test_only_the_confirmed_initialism_moves_the_guide(self):
        on, off = Session(self), Session(self, active=False)
        for r in (on, off):
            partial = r.send('ER')
            self.assertEqual(partial['display_line_index'], 2)
            p = r.send('p无料')
            self.assertEqual(p['display_line_index'], 3 if r is on else 2)
            self.assertEqual(r.service.audio(r.sid, p['seq'], VOICE), p)
            c = r.session.controller
            self.assertEqual(c.term_cue_count, int(r is on))
            self.assertIsNone(c.term_cue_failure)
            if r is on:
                self.assertEqual(c.diagnostics()['short_row_reason'], 'verified_acronym_after_identity')
            tail = r.send('明细')
            self.assertEqual(tail['display_line_index'], 3)
            self.assertEqual(tail['reading_progress']['cursor'], 30)
            self.assertEqual(r.send('')['display_line_index'], 3)
            self.assertEqual(r.send('防止')['display_line_index'], 4)
        # Match, colour and transcript have identical values throughout.
        for a, b in zip(on.packets, off.packets):
            for key in ('reading_cursor', 'transcript', 'alignment_transcript', 'candidate'):
                self.assertEqual(a[key], b[key])
            for key in ('cursor', 'line_index', 'raw_char_count', 'source', 'fresh'):
                self.assertEqual(a['reading_progress'][key], b['reading_progress'][key])

    def test_a_fresh_next_row_is_never_held(self):
        r = Session(self)
        self.assertEqual(r.finish_prefix()['display_line_index'], 3)
        p = r.send('明细防')
        self.assertGreater(p['reading_progress']['cursor'], 30)
        self.assertEqual(p['display_line_index'], 4)

    def test_rejects_ambiguous_nonlexical_model_and_weak_or_missing_windows(self):
        for changes, first, gap, second in [
                ({'repeat': True}, VOICE, False, 'p无料'),
                ({'row': '按产品ERP需要备货，'}, VOICE, False, 'p不要'),
                ({'row': '按产品ERP可用库存，'}, VOICE, False, 'p不用'),
                ({'row': '按产品ERP入库申请，'}, VOICE, False, 'p出库'),
                ({'row': '按产品ERP无料明细，'}, VOICE, False, 'p物料'),
                ({'identity': '采用1物1码，'}, VOICE, False, 'p无料'),
                ({'identity': '采用一台一批，'}, VOICE, False, 'p无料'),
                ({'row': '按产品ERP5物料明细，'}, VOICE, False, 'p5无料'),
                ({'row': '按产品ERPX物料明细，'}, VOICE, False, 'p无料'),
                ({}, VOICE, False, 'r无料'), ({}, VOICE, False, 'p无'),
                ({}, VOICE, True, 'p无料'), ({}, LOW, False, 'p无料'),
                ({}, VOICE, False, 'p物料')]:
            with self.subTest(changes=changes, weak=first is LOW, gap=gap, second=second):
                on, off = Session(self, **changes), Session(self, active=False, **changes)
                for r in (on, off):
                    r.send('ER', pcm=first)
                    if gap:
                        r.send('')
                    r.send(second)
                self.assertEqual(on.motion(), off.motion())
                self.assertEqual(on.session.controller.term_cue_count, 0)
                self.assertIsNone(on.session.controller.term_cue_failure)
        r = Session(self)
        r.send('ER')
        r.send('p无料', pcm=LOW)
        self.assertEqual(r.session.controller.term_cue_count, 0)

    def test_no_timer_replay_and_reset_after_pause_seek_or_stop(self):
        for action in ('pause', 'seek', 'stop'):
            with self.subTest(action=action):
                r = Session(self)
                r.finish_prefix()
                self.assertEqual(r.send('明细')['display_line_index'], 3)
                if action == 'seek':
                    self.assertEqual(r.service.seek(r.sid, 0)['reading_cursor'], 0)
                    self.assertIsNone(r.session.controller._term_prefix)
                    self.assertEqual(r.session.controller.term_cue_count, 0)
                elif action == 'stop':
                    stopped = r.service.stop(r.sid)
                    self.assertEqual(stopped['presentation']['visible_index'], 3)
                    self.assertEqual(stopped['reading_progress']['cursor'], 30)
                else:
                    for _ in range(3):
                        self.assertEqual(r.send('', pcm=LOW)['display_line_index'], 3)
                    final = r.send('防止', '串货', '和混', '淆', '仓库', '信息', '统一', '管理')
                    self.assertEqual(final['display_line_index'], 5)
                    self.assertEqual(final['reading_progress']['cursor'], 45)
                    self.assertTrue(all(0 <= y[2]-x[2] <= 1 for x,y in zip(r.motion(), r.motion()[1:])))

    def test_failure_preserves_previous_policy(self):
        r = Session(self)
        r.send('ER')
        with patch('speech.term_cue.qualify', side_effect=ValueError):
            self.assertEqual(r.send('p无料')['display_line_index'], 2)
        self.assertEqual(r.session.controller.term_cue_failure, 'ValueError')
        self.assertEqual(r.send('明细')['display_line_index'], 3)
