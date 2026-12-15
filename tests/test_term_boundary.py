"""P8 projects a misheard term ending only after independent speech resumes."""
import os
import unittest
from unittest.mock import patch

from server import make_service
from test_term_paint import Reading, LOW, VOICE


class TermBoundaryTests(unittest.TestCase):
    def test_two_literal_letters_can_release_row_end_with_one_empty_window(self):
        for word, parts, gap, next_parts in (
                ('组织精准召回。', ['组织精', '准召毁'], [''], ['防止']),
                ('组织精准召回。', ['组织精', '准', '召毁'], [], ['防止']),
                ('严格执行追溯，', ['严格执', '行追塑'], [''], ['防', '止'])):
            with self.subTest(word=word, gap=gap):
                on, off = Reading(self, word), Reading(self, word)
                off.session.term_paint.extended = False
                for r in (on, off):
                    base = r.send('系统', *parts)
                    self.assertEqual(base['reading_progress']['cursor'], 19)
                    for step in gap + next_parts[:-1]:
                        p = r.send(step, pcm=VOICE if step else LOW)
                        self.assertEqual(p['reading_progress']['cursor'], 19)
                        self.assertEqual(r.session.term_paint.count, 0)
                    p = r.send(next_parts[-1])
                    self.assertEqual(p['reading_cursor'], 19)
                    self.assertEqual(p['reading_progress']['cursor'], 22 if r is on else 19)
                    self.assertEqual(p['reading_progress'], p['asr_events'][0]['follow_input']['reading_progress'])
                    self.assertEqual(r.service.audio(r.sid, p['seq'], VOICE), p)
                    self.assertEqual(r.session.term_paint.count, int(r is on))
                    self.assertIsNone(r.session.term_paint.failure)
                    self.assertEqual(r.send('串货')['reading_progress']['cursor'], 24)
                self.assertEqual(on.control(), off.control())

    def test_stale_ambiguous_or_unrelated_observations_cannot_grant_a_term(self):
        for mode in ('seek', 'two_empty', 'noise', 'not_variant', 'duplicate',
                     'wrong_tail', 'number', 'stop', 'interrupted', 'missing_char'):
            with self.subTest(mode=mode):
                extra = ['组织精准召回。', '防止串货和混淆。'] if mode == 'duplicate' else []
                r = Reading(self, '组织精准召回。', extra=extra)
                r.send('系统', '组织精', '准召蕉' if mode == 'not_variant' else '准召毁')
                r.send('', pcm=LOW)
                if mode == 'seek':
                    r.service.seek(r.sid, 0)
                elif mode == 'two_empty':
                    r.send('')
                elif mode == 'interrupted':
                    r.send('', pcm=LOW)
                if mode == 'stop':
                    r.service.stop(r.sid)
                else:
                    delta = dict(wrong_tail='防卫', number='三十', missing_char='止串').get(mode, '防止')
                    r.send(delta, pcm=LOW if mode == 'noise' else VOICE)
                self.assertEqual(r.session.term_paint.count, 0)
                self.assertIsNone(r.session.term_paint.failure)

    def test_boundary_is_optional(self):
        for env in ({'JOYSUN_TERM_BOUNDARY': '0'}, {'JOYSUN_TERM_PAINT': '0'},
                    {'JOYSUN_PRESENTATION': '0'}, {}):
            with patch.dict(os.environ, env, clear=True):
                svc = make_service()
                self.addCleanup(svc.close)
                self.assertEqual(svc.status()['termBoundaryEnabled'], not env)
                if 'JOYSUN_TERM_BOUNDARY' in env:
                    self.assertTrue(svc.status()['termPaintEnabled'])
