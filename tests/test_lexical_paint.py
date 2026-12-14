"""Speech service + real matching, with controlled ASR windows and PCM."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from server import make_service
from speech.funasr_web_v04310 import FunASRWebService
from speech.lexical_paint import _only_collision

VOICE = (1500).to_bytes(2, 'little') * 3200
QUIET = bytes(6400)


class Reading:
    def __init__(self, case, prefix='来到', word='零售', rest='商店', *, repeat=False, **options):
        middle = prefix + word + rest + '和'
        rows = ['山间晚霞如锦，', '穿过林间小道，', middle, '林间溪水。',
                middle if repeat else '余音久久不散。']
        self.model = Mock()
        self.svc = FunASRWebService(model_factory=lambda **kw: self.model, **options)
        case.addCleanup(self.svc.close)
        with patch('speech.funasr_web_v04310.secrets.token_hex', return_value='b'*32):
            self.sid = self.svc.start(rows, alignment_lines=rows[:2]+[middle+rows[3], rows[4]])['id']
        self.session = self.svc.sessions[self.sid]
        self.packets = []
        for text in ['山间', '晚霞', '如锦', '穿过', '林间', '小道', prefix]:
            self.window(text)

    def window(self, text, pcm=VOICE):
        self.model.generate.side_effect = lambda is_final, **kw: [{'text': '' if is_final else text}]
        for _ in range(3):
            self.packets.append(self.svc.audio(self.sid, self.session.seq, pcm))
        return self.packets[-1]

    def control(self):
        fields = ('display_line_index', 'preparing_line_index', 'cue_state', 'switched', 'reason',
                  'recognition_pos', 'controller', 'reading_cursor', 'reading_advanced', 'transcript',
                  'alignment_transcript', 'matcher_evidence_chars', 'endpoint', 'final')
        return [(tuple(p[k] for k in fields),
                 {k: v for k, v in p['presentation'].items() if k != 'cursor'},
                 p['follow_recovery']['complete_row_handoff']) for p in self.packets]


class LexicalPaintTests(unittest.TestCase):
    def test_only_output_color_changes_and_exact_continuations_remain_green(self):
        for prefix, noise, word, rest in [('来到', '呃三', '零售', '商店'),
                                          ('收到', '一', '零部件', '清单'),
                                          ('附近', '又二', '零食', '超市')]:
            with self.subTest(prefix=prefix):
                on = Reading(self, prefix, word, rest)
                off = Reading(self, prefix, word, rest, lexical_paint_active=False)
                for r in (on, off):
                    r.window(noise)
                    partial = r.window(word)
                    self.assertEqual(partial['reading_progress']['cursor'], 14)
                    for delta in (rest, '和林间', '溪水'):
                        packet = r.window(delta)
                        paint = packet['reading_progress']
                        self.assertEqual(paint, packet['asr_events'][-1]['follow_input']['reading_progress'])
                        self.assertEqual(packet['presentation']['cursor'], paint['cursor'])
                        self.assertTrue(packet['controller']['trusted_match'])
                        self.assertEqual(r.session.follow_bridge.last_reading_progress['cursor'], 14)
                        self.assertTrue(r.session.matcher.inner._supported(r.session.matcher.inner._path)[1])
                        if r is on:
                            self.assertEqual(paint['cursor'], packet['reading_cursor'])
                            self.assertTrue(paint['advanced'] and paint['fresh'])
                            self.assertEqual(paint['source'], 'committed')
                        else:
                            self.assertEqual(paint['cursor'], 14)
                    self.assertEqual(packet['follow_recovery']['lexical_paint']['applied_count'],
                                     3 if r is on else 0)
                    for delta in ('余音久久', '不散'):
                        p = r.window(delta)
                        if r is on:
                            self.assertEqual(p['reading_progress']['cursor'], p['reading_cursor'])
                            self.assertEqual(p['presentation']['action'], 'base')
                    self.assertEqual(p['reading_progress']['raw_char_count'], 7 if r is on else 2)
                self.assertEqual(on.control(), off.control())
                self.assertEqual(on.session.follow_bridge.last_reading_progress,
                                 off.session.follow_bridge.last_reading_progress)

    def test_real_numbers_and_ambiguous_compounds_remain_protected(self):
        cases = [('库存','零件','余料'), ('送达','零台','机器'), ('售价','零元','包邮'),
                 ('还有','零点','五米'), ('温度','零度','左右'), ('评分','零星','评级'),
                 ('当天','零售','后投诉'), ('倡导','零食','物浪费'), ('当天','零食','品投诉'),
                 ('目标','零散','装运输'), ('编号','零售','商店'), ('型号','零售','终端'),
                 ('送达','0售','商店'), ('送达','〇售','商店'), ('送达','零，售','商店'),
                 ('批次','A0','设备'), ('剩余','零个','零件'), ('用量','零克','左右')]
        for prefix, word, rest in cases:
            with self.subTest(word=prefix+word+rest):
                self.check_protected(prefix, word, rest, ['有一', word, rest, '和林间'])

    def check_protected(self, prefix, word, rest, deltas, **kw):
        on = Reading(self, prefix, word, rest, **kw)
        off = Reading(self, prefix, word, rest, lexical_paint_active=False, **kw)
        for delta in deltas:
            a, b = on.window(delta), off.window(delta)
            self.assertEqual(a['reading_progress'], b['reading_progress'])
            diag = a['follow_recovery']['lexical_paint']
            self.assertEqual(diag['applied_count'], 0)
            self.assertIsNone(diag['failure'])
        self.assertEqual(on.control(), off.control())

    def test_not_enough_proof_or_bad_raw_form(self):
        for parts in [('有一', '0售', '商店'), ('有一', '〇售', '商店'),
                      ('有一', '零，售', '商店'), ('有1', '零售', '商店'),
                      ('有一零售', '商店'), ('有一', '零售商店'),
                      ('有一', '', '零售', '商店'), ('有一', '零售', '门店')]:
            with self.subTest(parts=parts):
                self.check_protected('来到', '零售', '商店', parts)
        self.check_protected('来到', '零售', '商店', ['有一','零售','商店'], repeat=True)

    def test_new_numeric_mismatch_does_not_inherit_a_lexical_grant(self):
        r = Reading(self, rest='商店零台')
        for part in ('又一', '零售', '商店'):
            p = r.window(part)
        self.assertEqual(p['reading_progress']['cursor'], 18)
        for part in ('一零台', '和林间', '溪水'):
            p = r.window(part)
            self.assertEqual(p['follow_recovery']['lexical_paint']['applied_count'], 1)
            self.assertEqual(p['reading_progress']['cursor'], 18)

    def test_deduplicated_conflict_pairs_are_not_position_proof(self):
        m = Mock(transcript='甲10售乙10售', script='甲0售乙0售',
                 _path=[(2, 3, 1, 2, True), (6, 7, 4, 5, True)])
        self.assertFalse(_only_collision(m, 6, 4))
        m._path.pop(0)
        self.assertTrue(_only_collision(m, 6, 4))

    def test_quiet_endpoint_and_manual_seek_invalidate_evidence(self):
        for mode in ('quiet', 'endpoint', 'seek', 'source'):
            with self.subTest(mode=mode):
                r = Reading(self)
                r.window('又一')
                r.window('零售')
                if mode == 'endpoint':
                    r.window('', QUIET)
                    self.assertTrue(r.window('', QUIET)['endpoint'])
                elif mode == 'seek':
                    r.svc.seek(r.sid, 2)
                elif mode == 'source':
                    r.session.matcher.inner._source_event_spans.clear()
                p = r.window('商店', QUIET if mode == 'quiet' else VOICE)
                self.assertEqual(p['follow_recovery']['lexical_paint']['applied_count'], 0)
                self.assertIsNone(p['follow_recovery']['lexical_paint']['failure'])

    def test_no_rollback_on_hold_duplicates_or_export_and_no_bleed_after_seek(self):
        with TemporaryDirectory() as directory:
            r = Reading(self, diagnostics_dir=directory)
            r.window('又一')
            r.window('零售')
            first = r.window('商店')
            self.assertEqual(first['reading_progress']['cursor'], 18)
            self.assertEqual(r.svc.audio(r.sid, first['seq'], VOICE), first)
            for packet in (r.window('', QUIET), r.window('', QUIET), r.svc.stop(r.sid)):
                self.assertEqual(packet['reading_progress']['cursor'], 18)
                self.assertFalse(packet['reading_progress']['fresh'])
                self.assertEqual(packet['reading_progress']['source'], 'hold')
            saved = json.loads((Path(directory)/packet['diagnostics_file']).read_text(encoding='utf8'))
            self.assertEqual(saved['follow_recovery']['lexical_paint']['applied_count'], 1)
            self.assertEqual(saved['rows'][-1]['reading_progress'], packet['reading_progress'])
            self.assertEqual(first['reading_progress']['source'], 'committed')
            self.assertEqual(first['presentation']['cursor'], 18)
        r = Reading(self)
        for delta in ['又一','零售','商店']:
            r.window(delta)
        reset = r.svc.seek(r.sid, 0)['reading_progress']
        self.assertTrue(reset['reset'])
        self.assertEqual(reset['cursor'], 0)
        self.assertEqual(r.window('山间')['follow_recovery']['lexical_paint']['applied_count'], 0)

    def test_optional_failure_and_feature_switch_preserve_original_pipeline(self):
        r = Reading(self)
        r.window('又一')
        r.window('零售')
        with patch('speech.lexical_paint._prove', side_effect=ValueError):
            p = r.window('商店')
        self.assertEqual(p['follow_recovery']['lexical_paint']['failure'], 'ValueError')
        self.assertEqual(p['reading_progress'], r.session.follow_bridge.last_reading_progress)
        self.assertEqual(p['reading_cursor'], 18)
        with patch.dict(os.environ, {'JOYSUN_LEXICAL_PAINT':'0'}):
            service = make_service()
            self.addCleanup(service.close)
            self.assertFalse(service.status()['lexicalPaintEnabled'])
            self.assertTrue(service.status()['completeRowHandoffEnabled'])
