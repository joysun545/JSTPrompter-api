"""P9. After a local gap, color only through the last supported Han glyph."""
import os
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from server import make_service
from speech.funasr_web_v04310 import FunASRWebService
from test_tail_paint import Reader, VOICE


class ReadGap(Reader):
    def __init__(self, case, line='门店收到了多少货物', *, protocol=1, delta=None, **options):
        self.model = Mock()
        self.service = FunASRWebService(model_factory=lambda **kw: self.model, **options)
        case.addCleanup(self.service.close)
        lines = ['今天清点库存，', '仓库堆放整齐，', line+'，', '请按时安排入库。']
        with patch('speech.funasr_web_v04310.secrets.token_hex', return_value='a'*32):
            self.sid = self.service.start(lines, 0, {'numericPaintVersion': protocol}, lines)['id']
        self.session = self.service.sessions[self.sid]
        self.packets = []
        for part in ('今天', '清点', '库存', '仓库', '堆放', '整齐', line[:2], line[2:5]):
            self.send(part)
        self.opening = self.send(line[6] if delta is None else delta)


class PartialTailTests(TestCase):
    def check(self, packet, cursor):
        r = packet['reading_progress']
        self.assertEqual(r['cursor'], cursor)
        self.assertEqual(r, packet['follow_recovery']['reading_progress'])
        self.assertEqual(packet['presentation']['cursor'], cursor)
        self.assertIsNone(packet['follow_recovery']['tail_paint']['failure'])
        for e in packet['asr_events']:
            if 'follow_input' in e:
                self.assertEqual(e['follow_input']['reading_progress'], r)
                self.assertEqual(e['presentation'], packet['presentation'])

    def test_gap_keeps_the_literal_prefix_without_moving_the_matcher(self):
        for line in ('门店收到了多少货物', '工厂退回了多少产品', '地方接到了相关信息'):
            with self.subTest(line=line):
                on, off = ReadGap(self, line), ReadGap(self, line, partial_tail_active=False)
                old = deepcopy(on.opening)
                self.check(on.opening, 19)
                self.assertEqual(on.opening['reading_progress']['raw_char_count'], 7)
                self.assertEqual(on.opening['reading_cursor'], 20)
                self.assertEqual(on.session.follow_bridge.last_reading_progress['cursor'], 20)
                self.check(off.opening, 20)
                self.assertEqual(on.service.audio(on.sid, old['seq'], VOICE), old)
                for r in (on, off):
                    r.send(line[7:])
                    self.check(r.packets[-1], 21)
                self.assertEqual(on.opening, old)
                self.assertEqual(on.control(), off.control())

    def test_an_empty_window_cannot_confirm_and_each_new_piece_needs_support(self):
        r = ReadGap(self)
        self.check(r.send(), 19)
        self.check(r.send('货'), 20)
        self.assertEqual(r.packets[-1]['reading_progress']['raw_char_count'], 8)
        self.check(r.send(), 20)
        self.check(r.send('物'), 21)
        self.assertEqual(r.packets[-1]['follow_recovery']['tail_paint']['partial_count'], 2)

    def test_reset_stop_or_buffered_packets_do_not_release_a_withheld_character(self):
        r = ReadGap(self)
        self.check(r.send(n=1), 19)
        self.check(r.service.stop(r.sid), 19)
        r = ReadGap(self)
        self.assertTrue(r.service.seek(r.sid, 0)['reading_progress']['reset'])
        self.assertIsNone(r.session.tail_paint.pending)
        self.assertEqual(r.session.tail_paint.partial_count, 0)

    def test_quantity_identifier_complete_and_legacy_follow_existing_policy(self):
        for line, kwargs in [('门店收到了多少货物', {'protocol': None}),
                             ('门店收到了多少货物', {'protocol': True}),
                             ('门店收到了多少货物', {'delta': '多少货'}),
                             ('门店收到了多少V2', {}),
                             ('门店收到了多少三台', {})]:
            with self.subTest(line=line, options=kwargs):
                on = ReadGap(self, line, **kwargs)
                off = ReadGap(self, line, partial_tail_active=False, **kwargs)
                self.assertEqual(on.opening['reading_progress'], off.opening['reading_progress'])
                self.assertEqual(on.session.tail_paint.partial_count, 0)
                self.assertIsNone(on.session.tail_paint.failure)

    def test_switch(self):
        for name in ('JOYSUN_PARTIAL_TAIL', 'JOYSUN_TAIL_PAINT', 'JOYSUN_PRESENTATION'):
            with patch.dict(os.environ, {name: '0'}, clear=True):
                service = make_service()
                self.addCleanup(service.close)
                self.assertFalse(service.status()['partialTailEnabled'])
