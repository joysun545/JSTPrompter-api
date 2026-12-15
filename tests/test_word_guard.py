"""P8: a word substituted for a count is not evidence for its value."""
import os
import unittest
from unittest.mock import patch

from server import make_service
from test_numeric_paint import BEGIN, LOW, MASK, REST, TAIL, Reading


class WordGuardTests(unittest.TestCase):
    def test_surrounding_words_do_not_confirm_a_number(self):
        for chunks in (['剩余', '巴士'], ['剩', '余其', '实'], ['剩余巴', '士'], ['剩余', '石']):
            with self.subTest(chunks=chunks):
                on, off = Reading(self), Reading(self, word_guard_active=False)
                for r in (on, off):
                    r.read(chunks+TAIL+REST[:7])
                self.assertEqual(on.controls(), off.controls())
                for new, old in zip(on.packets, off.packets):
                    stripped = dict(new['reading_progress'])
                    masks = stripped.pop('unconfirmed_numbers', None)
                    self.assertEqual(stripped, old['reading_progress'])
                    self.assertEqual(masks, MASK if stripped['line_index'] > 2 or
                                     (stripped['line_index'] == 2 and stripped['raw_char_count'] > 2)
                                     else None)
                    if new['inference_update']:
                        self.assertEqual(new['asr_events'][-1]['follow_input']['reading_progress'],
                                         new['reading_progress'])
                stopped = on.service.stop(on.sid)
                diag = stopped['follow_recovery']['numeric_paint']
                self.assertEqual(diag['word_exclusions'], 1)
                self.assertEqual(diag['last_application']['reason'], 'word_in_count_slot')
                self.assertFalse(diag['last_application']['projected'])
                self.assertIsNone(diag['failure'])
                self.assertEqual(stopped['reading_progress']['unconfirmed_numbers'], MASK)

    def test_first_commit_at_four_suffix_characters_keeps_the_count_unconfirmed(self):
        for value in ('8', '80'):
            for suffix in (['箱正', '在运'], ['箱正在运']):
                with self.subTest(value=value, suffix=suffix):
                    r = Reading(self, middle=['剩余'+value+'箱正在运输', '前往北方工厂，'])
                    first = r.read(['剩余', '其实']+suffix)['reading_progress']
                    mask = [dict(line_index=2, start=2, end=2+len(value))]
                    self.assertEqual(first['cursor'], 18+len(value))
                    self.assertEqual(first['unconfirmed_numbers'], mask)
                    after = r.read(['输前', '往北', '方工厂'])['reading_progress']
                    self.assertEqual(after['unconfirmed_numbers'], mask)
                    self.assertIsNone(r.session.numeric_paint.failure)

    def test_no_extra_mask_for_a_value_missing_count_or_invalid_anchor(self):
        for chunks in (['剩余', '八', '十'], ['剩余', '80'], ['剩余', '八十'],
                       ['剩余', 'BOM'], ['剩余'], ['剩余', '负二十'], ['剩余', '2.0'],
                       ['剩余', '八十', '其实'], ['余', '其实'], ['剩余', '还需要检查']):
            with self.subTest(chunks=chunks):
                r = Reading(self)
                r.read(chunks+TAIL)
                self.assertEqual(r.session.numeric_paint.word_count, 0)
                self.assertIsNone(r.session.numeric_paint.failure)

    def test_no_crossing_pause_ambiguity_or_protected_tokens(self):
        for reason in ('inactive', 'empty', 'repeated', 'model', 'decimal', 'wrong_unit'):
            with self.subTest(reason=reason):
                rows = {'model': ['货号80箱正在运输', '前往北方工厂，'],
                        'decimal': ['剩余8.0箱正在运输', '前往北方工厂，']}.get(reason)
                r = Reading(self, middle=rows, repeat=reason == 'repeated')
                r.window('货号' if reason == 'model' else '剩余')
                if reason == 'inactive':
                    r.window('其实', LOW)
                else:
                    r.window('其实')
                if reason == 'empty':
                    r.window('')
                r.read(['包正' if reason == 'wrong_unit' else '箱正'] + TAIL[1:])
                self.assertEqual(r.session.numeric_paint.word_count, 0)
                self.assertIsNone(r.session.numeric_paint.failure)

    def test_seek_reset_and_legacy_client(self):
        r = Reading(self)
        self.assertEqual(r.read(['剩余', '其实']+TAIL)['reading_progress']['unconfirmed_numbers'], MASK)
        self.assertNotIn('unconfirmed_numbers', r.service.seek(r.sid, 0)['reading_progress'])
        self.assertNotIn('unconfirmed_numbers', r.read(BEGIN+['剩余', '八十']+TAIL)['reading_progress'])
        for old in (Reading(self, protocol=None), Reading(self, protocol=True),
                    Reading(self, numeric_paint_active=False), Reading(self, word_guard_active=False)):
            self.assertNotIn('unconfirmed_numbers', old.read(['剩余', '其实']+TAIL)['reading_progress'])

    def test_switch(self):
        for env in ({'JOYSUN_WORD_GUARD':'0'}, {'JOYSUN_NUMERIC_PAINT':'0'},
                    {'JOYSUN_PRESENTATION':'0'}, {}):
            with patch.dict(os.environ, env, clear=True):
                svc = make_service()
                self.addCleanup(svc.close)
                self.assertEqual(svc.status()['wordGuardEnabled'], not env)
