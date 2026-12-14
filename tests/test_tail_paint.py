"""P5 integration checks with the real alignment pipeline and scripted ASR."""
from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from server import make_service
from speech.funasr_web_v04310 import FunASRWebService

VOICE = (1500).to_bytes(2, 'little') * 3200
QUIET = bytes(6400)


class Reader:
    def __init__(self, case, line='沿着河岸看见远山', split=3, length=6, **options):
        self.model = Mock()
        self.service = FunASRWebService(model_factory=lambda **kw: self.model, **options)
        case.addCleanup(self.service.close)
        lines = [line+'。']
        with patch('speech.funasr_web_v04310.secrets.token_hex', return_value='a'*32):
            self.sid = self.service.start(lines, alignment_lines=lines)['id']
        self.session = self.service.sessions[self.sid]
        self.packets = []
        for text in (line[:3], line[3:6], line[6]+'风'):
            self.send(text)
        self.send(n=6, quiet=True)
        self.send(line[:split])
        self.opening = self.send(line[split:length])

    def send(self, text='', *, n=3, quiet=False, endpoint=''):
        self.model.generate.side_effect = lambda is_final, **kw: [{'text': endpoint if is_final else text}]
        for _ in range(n):
            p = self.service.audio(self.sid, self.session.seq, QUIET if quiet else VOICE)
            self.packets.append(p)
        return p

    def control(self):
        fields = ('display_line_index', 'preparing_line_index', 'cue_state', 'switched',
                  'reason', 'controller', 'recognition_pos', 'reading_cursor', 'reading_advanced',
                  'matcher_confidence', 'matcher_advanced', 'endpoint', 'final', 'audio_samples',
                  'transcript', 'alignment_transcript')
        return [(tuple(p[k] for k in fields),
                 {k:v for k,v in p['presentation'].items() if k != 'cursor'},
                 p['follow_recovery']['complete_row_handoff'],
                 p['follow_recovery']['lexical_paint']) for p in self.packets]


class TailPaintTests(TestCase):
    def check_paint(self, p, cursor, fresh=False):
        r = p['reading_progress']
        self.assertEqual(r['cursor'], cursor)
        self.assertEqual((r['advanced'], r['fresh']), (fresh, fresh))
        self.assertEqual(r['source'], 'committed' if fresh else 'hold')
        self.assertEqual(p['presentation']['cursor'], cursor)
        self.assertEqual(p['follow_recovery']['reading_progress'], r)
        self.assertIsNone(p['follow_recovery']['tail_paint']['failure'])
        for ev in p['asr_events']:
            if 'follow_input' in ev:
                self.assertEqual(ev['follow_input']['reading_progress'], r)
                self.assertEqual(ev['presentation'], p['presentation'])

    def test_double_deletion_holds_one_letter_only_and_real_endpoint_restores(self):
        for line in ('沿着河岸看见远山', '穿过树林听见鸟鸣', '雨后天边出现彩虹'):
            with self.subTest(line=line):
                on = Reader(self, line)
                off = Reader(self, line, tail_paint_active=False)
                self.check_paint(on.opening, 7)
                self.check_paint(off.opening, 8, True)
                self.assertEqual(on.session.follow_bridge.last_reading_progress['cursor'], 8)
                self.assertEqual(on.opening['reading_progress']['raw_char_count'], 7)
                saved = deepcopy(on.opening)
                self.assertEqual(on.service.audio(on.sid, 20, VOICE), saved)
                for r in (on, off):
                    r.send(line[6])
                    r.send(n=6, quiet=True, endpoint=line[7])
                    r.packets.append(r.service.stop(r.sid))
                for p in on.packets[20:29]:
                    self.check_paint(p, 7)
                receipt = on.packets[29]
                self.assertTrue(receipt['endpoint'])
                self.assertEqual(len(receipt['asr_events']), 2)
                self.check_paint(receipt, 8, True)
                self.assertEqual(receipt['reading_progress']['raw_char_count'], 9)
                self.assertEqual(receipt['follow_recovery']['tail_paint']['confirmed_count'], 1)
                self.assertEqual(on.control(), off.control())
                self.assertEqual(saved, on.opening)

    def test_single_letter_receipt_across_alternate_asr_splits(self):
        for split in range(1, 7):
            with self.subTest(split=split):
                r = Reader(self, split=split, length=7)
                self.check_paint(r.opening, 7)
                self.check_paint(r.send(n=6, quiet=True, endpoint='山'), 8, True)

    def test_complete_word_split_word_and_anchored_correction(self):
        for parts in [('远山',), ('远','山'), ('近','沿着河岸','看见远山')]:
            r = Reader(self)
            for text in parts[:-1]:
                self.check_paint(r.send(text), 7)
            self.check_paint(r.send(parts[-1]), 8, True)

    def test_silence_noise_lone_letter_stale_generation_and_stop_do_not_confirm(self):
        for case in ('silence','wrong','lone','stale','new_generation','stop','quiet'):
            with self.subTest(case=case):
                r = Reader(self)
                if case == 'quiet':
                    r.send('远山', quiet=True)
                elif case == 'lone':
                    r.send('山')
                elif case != 'silence':
                    r.send('远')
                if case == 'stale':
                    r.send(n=21)
                if case == 'new_generation':
                    r.send(n=6, quiet=True)
                    r.send('山')
                elif case == 'stop':
                    r.send(n=1, quiet=True, endpoint='山')
                elif case not in ('lone','quiet'):
                    r.send(n=6, quiet=True, endpoint={'wrong':'林','stale':'山'}.get(case,''))
                for p in r.packets[20:]:
                    self.check_paint(p, 7)
                stop = r.service.stop(r.sid)
                self.check_paint(stop, 7)
                self.assertEqual(stop, r.service.stop(r.sid))

    def test_normal_advance_wins_and_seek_discards_the_gap(self):
        r = Reader(self, '我们今天到达山脚准备登山')
        self.check_paint(r.opening, 7)
        p = r.send('山脚准')
        self.check_paint(p, 9, True)
        self.assertEqual(p['follow_recovery']['tail_paint']['caught_up_count'], 1)
        r = Reader(self)
        r.send('远')
        p = r.service.seek(r.sid, 0)
        self.assertTrue(p['reading_progress']['reset'])
        self.assertIsNone(r.session.tail_paint.pending)
        resumed = r.send('山')
        self.assertEqual(resumed['reading_progress']['cursor'], 0)
        self.assertFalse(resumed['follow_recovery']['tail_paint']['pending'])

    def test_quantity_model_and_numeric_spans_stay_with_existing_paint(self):
        for line in ('沿着河岸一台设备','沿着河岸V2手册','沿着河岸看见三台'):
            p = Reader(self, line).opening
            old = Reader(self, line, tail_paint_active=False).opening
            self.assertEqual(p['reading_progress'], old['reading_progress'])
            self.assertEqual(p['follow_recovery']['tail_paint']['deferred_count'], 0)

    def test_projection_error_does_not_invent_progress_or_stop_the_reader(self):
        r = Reader(self, '我们今天到达山脚准备登山')
        with patch('speech.tail_paint._Pending.confirm', side_effect=RuntimeError):
            p = r.send(n=1)
        self.assertEqual(p['reading_progress']['cursor'], 7)
        self.assertEqual(p['follow_recovery']['tail_paint']['failure'], 'RuntimeError')
        recovered = r.send('山脚准', n=2)
        self.assertEqual(recovered['reading_progress']['cursor'], 9)
        self.assertTrue(recovered['reading_progress']['advanced'])
        self.assertTrue(r.service.stop(r.sid)['final'])

    def test_diagnostics_and_switch(self):
        with TemporaryDirectory() as tmp:
            r = Reader(self, diagnostics_dir=Path(tmp))
            r.send('远山')
            r.service.stop(r.sid)
            obj = json.loads(next(Path(tmp).glob('*.json')).read_text(encoding='utf8'))
            self.assertEqual(obj['follow_recovery']['tail_paint']['confirmed_count'], 1)
            events = {e['event_id'][3]: e for e in obj['inference_events'] if 'follow_input' in e}
            for seq, cursor in [(20,7), (23,8)]:
                self.assertEqual(events[seq]['presentation']['cursor'], cursor)
                self.assertEqual(events[seq]['follow_input']['reading_progress']['cursor'], cursor)
        for name in ('JOYSUN_TAIL_PAINT','JOYSUN_PRESENTATION'):
            with patch.dict(os.environ, {name:'0'}):
                service = make_service()
                self.addCleanup(service.close)
                self.assertFalse(service.status()['tailPaintEnabled'])
