"""P6/P7 integration against the real matcher, service and cue controller."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from server import make_service
from speech.display_alignment_v0439 import DisplayLayout
from speech.funasr_web_v04310 import FunASRWebService
from speech.numeric_paint import _heard_integer, _span

VOICE = (1450).to_bytes(2, 'little') * 3200
LOW = (35).to_bytes(2, 'little') * 3200
MASK = [dict(line_index=2, start=2, end=4)]
BEGIN = ['今天', '清点', '库存', '仓库', '堆放', '整齐']
TAIL = ['箱正', '在运输', '前往', '北方', '工厂']
REST = ['请按', '时间', '领取物资', '务必', '登记', '入库', '清单',
        '取走', '剩下', '备品', '最后', '记得', '关门']


class Reading:
    def __init__(self, case, *, prefix='剩余', repeat=False, protocol=1, middle=None, **options):
        rows = ['今天清点库存，', '仓库堆放整齐，', prefix+'80箱正在运输', '前往北方工厂，',
                '请按时间领取物资，', '务必登记入库清单。', '取走剩下备品，', '最后记得关门。']
        if middle:
            rows[2:4] = middle
        if repeat:
            rows.extend(['箱正在运输', '前往北方工厂，'])
        self.model = Mock()
        self.service = FunASRWebService(model_factory=lambda **kw: self.model, **options)
        case.addCleanup(self.service.close)
        capture = None if protocol is None else {'numericPaintVersion': protocol}
        with patch('speech.funasr_web_v04310.secrets.token_hex', return_value='a'*32):
            self.sid = self.service.start(rows, 0, capture, rows[:2]+[rows[2]+rows[3]]+rows[4:])['id']
        self.session = self.service.sessions[self.sid]
        self.packets = []
        self.read(BEGIN)

    def window(self, delta, pcm=VOICE):
        self.model.generate.side_effect = lambda is_final, **kw: [{'text': '' if is_final else delta}]
        for _ in range(3):
            self.packets.append(self.service.audio(self.sid, self.session.seq, pcm))
        return self.packets[-1]

    def read(self, parts):
        for part in parts:
            self.window(part)
        return self.packets[-1]

    def controls(self):
        keys = ('display_line_index', 'preparing_line_index', 'recognition_pos', 'controller',
                'reading_cursor', 'reading_advanced', 'transcript', 'alignment_transcript',
                'matcher_evidence_chars', 'endpoint', 'final')
        return [(tuple(p[k] for k in keys),
                 {k: v for k, v in p['presentation'].items() if k != 'cursor'})
                for p in self.packets]


class NumericPaintTests(unittest.TestCase):
    def test_projection_is_display_only_and_survives_catch_up_and_stop(self):
        for spoken in ('二十', '十八', '20'):
            with self.subTest(spoken=spoken):
                on, off = Reading(self), Reading(self, numeric_paint_active=False)
                for r in (on, off):
                    before = r.read(['剩余', spoken]+TAIL[:2])
                    self.assertNotIn('unconfirmed_numbers', before['reading_progress'])
                    self.assertEqual(before['reading_progress']['cursor'], 14)
                    pkt = r.window('前往')
                    self.assertEqual(r.service.audio(r.sid, pkt['seq'], VOICE), pkt)
                    self.assertEqual(r.session.follow_bridge.last_reading_progress['cursor'], 14)
                    self.assertEqual(pkt['reading_cursor'], 23)
                    self.assertEqual(pkt['reading_progress']['cursor'], 23 if r is on else 14)
                    if r is on:
                        self.assertTrue(pkt['follow_recovery']['numeric_paint']['last_application']['projected'])
                    r.read(TAIL[3:]+REST)
                    last = r.service.stop(r.sid)
                    self.assertEqual(last, r.service.stop(r.sid))
                    self.assertEqual(last['reading_progress']['cursor'], 55)
                    self.assertEqual(last['reading_progress'].get('unconfirmed_numbers'), MASK if r is on else None)
                self.assertEqual(on.controls(), off.controls())
                self.assertEqual(on.session.follow_bridge.last_reading_progress,
                                 off.session.follow_bridge.last_reading_progress)
                for p in on.packets:
                    value = p['reading_progress']
                    self.assertEqual(p['presentation']['cursor'], value['cursor'])
                    self.assertEqual(p['follow_recovery']['reading_progress'], value)
                    if p['inference_update']:
                        self.assertEqual(p['asr_events'][-1]['follow_input']['reading_progress'], value)
                    if value['cursor'] > 14:
                        self.assertEqual(value['unconfirmed_numbers'], MASK)

    def test_no_shared_digit_only_masks_a_native_advance(self):
        on, off = Reading(self), Reading(self, protocol=None)
        for r in (on, off):
            p = r.read(['剩余', '十六']+TAIL+REST)
            if r is on:
                self.assertEqual(p['reading_progress']['unconfirmed_numbers'], MASK)
                diag = p['follow_recovery']['numeric_paint']
                self.assertEqual(diag['applied_count'], 1)
                self.assertFalse(diag['last_application']['projected'])
        for a, b in zip(on.packets, off.packets):
            stripped = dict(a['reading_progress'])
            stripped.pop('unconfirmed_numbers', None)
            self.assertEqual(stripped, b['reading_progress'])
        self.assertEqual(on.controls(), off.controls())

    def test_correct_split_or_missing_values_do_not_trigger(self):
        for parts in (['八十'], ['八', '十'], ['80'], ['8', '0'], [''], ['负二十'], ['1,000']):
            with self.subTest(parts=parts):
                on, off = Reading(self), Reading(self, numeric_paint_active=False)
                for r in (on, off):
                    r.read(['剩余']+parts+TAIL)
                self.assertEqual([p['reading_progress'] for p in on.packets],
                                 [p['reading_progress'] for p in off.packets])
                self.assertEqual(on.controls(), off.controls())
                self.assertIsNone(on.session.numeric_paint.failure)
                self.assertEqual(on.session.numeric_paint.count, 0)

    def test_a_missing_prefix_is_not_a_noisy_syllable(self):
        for prefix, spoken in [('严禁发售', ''), ('严禁发售', '发售'), ('现剩余', '现剩')]:
            with self.subTest(prefix=prefix, spoken=spoken):
                r = Reading(self, prefix=prefix)
                r.read([spoken, '二十']+TAIL)
                self.assertEqual(r.session.numeric_paint.count, 0)
                self.assertIsNone(r.session.numeric_paint.failure)
        r = Reading(self, prefix='现剩余')
        p = r.read(['现剩于剩', '二十']+TAIL)
        self.assertEqual(p['reading_progress']['unconfirmed_numbers'], [dict(line_index=2, start=3, end=5)])

    def test_need_unique_continuation_and_multiple_voiced_windows(self):
        for repeat, parts in [(True, TAIL), (False, ['箱正在运输前往']), (False, ['正在', '运输', '前往'])]:
            r = Reading(self, repeat=repeat)
            r.read(['剩余', '二十']+parts)
            self.assertEqual(r.session.numeric_paint.count, 0)
            self.assertIsNone(r.session.numeric_paint.failure)
        r = Reading(self)
        r.read(['剩余', '二十']+TAIL[:2])
        self.assertNotIn('unconfirmed_numbers', r.window('前往', LOW)['reading_progress'])
        self.assertNotIn('unconfirmed_numbers', r.read(TAIL[3:])['reading_progress'])
        p = r.read(REST[:3])
        self.assertEqual(p['reading_progress']['unconfirmed_numbers'], MASK)

    def test_seek_and_new_epoch_discard_proof(self):
        r = Reading(self)
        before = r.read(['剩余', '二十']+TAIL)
        self.assertEqual(before['reading_progress']['unconfirmed_numbers'], MASK)
        seek = r.service.seek(r.sid, 0)
        self.assertNotEqual(before['reading_progress']['epoch'], seek['reading_progress']['epoch'])
        self.assertNotIn('unconfirmed_numbers', seek['reading_progress'])
        self.assertEqual(r.session.numeric_paint.count, 0)
        p = r.read(BEGIN+['剩余', '八十']+TAIL)
        self.assertNotIn('unconfirmed_numbers', p['reading_progress'])
        self.assertEqual(p['reading_progress']['cursor'], 27)

    def test_stop_silence_or_internal_failure_cannot_grant_color(self):
        for mode in ('stop', 'silence', 'failure'):
            r = Reading(self)
            r.read(['剩余', '二十']+TAIL[:2])
            if mode == 'silence':
                for _ in range(2):
                    r.window('', bytes(6400))
            if mode == 'failure':
                with patch('speech.numeric_paint._exact_tail', side_effect=ValueError):
                    r.window('前往')
                self.assertEqual(r.session.numeric_paint.failure, 'ValueError')
            end = r.service.stop(r.sid)
            self.assertNotIn('unconfirmed_numbers', end['reading_progress'])
            self.assertNotIn('error', end)
            self.assertEqual(r.session.numeric_paint.count, 0)

    def test_flags_and_old_clients(self):
        for version in (None, 0, True, 1.0, '1', 2):
            r = Reading(self, protocol=version)
            p = r.read(['剩余', '二十']+TAIL)
            self.assertNotIn('numeric_paint', p['follow_recovery'])
            self.assertNotIn('unconfirmed_numbers', p['reading_progress'])
        for env in ({'JOYSUN_NUMERIC_PAINT': '0'}, {'JOYSUN_PRESENTATION': '0'}, {}):
            with patch.dict(os.environ, env, clear=True):
                service = make_service()
                self.addCleanup(service.close)
                self.assertEqual(service.status()['numericPaintEnabled'], not env)
        with patch.dict(os.environ, JOYSUN_NUMERIC_PAINT='auto'), self.assertRaises(ValueError):
            make_service()

    def test_only_one_unsplit_plain_count(self):
        for text in ('型号80箱', '货号80箱', 'A80箱', '080箱', '80号', '80.5箱', '负80箱',
                     '1,080箱', '80箱另有20箱', '八十箱', '80%'):
            raw = text+'正在运往北方工厂'
            layout = DisplayLayout([raw], [raw])
            view = SimpleNamespace(layout=layout, suffix_window=40)
            self.assertIsNone(_span(view, 0, layout.total_chars, 6), text)
        rows = ['剩余8', '0箱正在运往北方工厂']
        layout = DisplayLayout([''.join(rows)], rows)
        self.assertIsNone(_span(SimpleNamespace(layout=layout, suffix_window=40), 2, layout.total_chars, 6))
        for raw in ('价格1,000', '楼层-20', '幅度+20', '型号20', '余下二点零', '余下2.0', '余下020'):
            self.assertIsNone(_heard_integer(raw), raw)
        self.assertEqual(_heard_integer('余下二十'), '20')


class QuantityRecoveryTests(unittest.TestCase):
    def test_split_count_before_ordinal_does_not_swallow_later_counts(self):
        middle = ['剩余80箱，', '第二个仓库', '还有一批库存。']
        for start, expected in [('剩余二', MASK), ('剩余八', None)]:
            on, off = (Reading(self, middle=middle, numeric_recovery_active=flag) for flag in (True, False))
            for r in (on, off):
                p = r.read([start, '十箱', '第二', '个仓库', '还有', '一批', '库存'])
                if r is on:
                    self.assertEqual(p['reading_progress']['cursor'], 28)
                    self.assertEqual(p['reading_progress'].get('unconfirmed_numbers'), expected)
                self.assertIsNone(r.session.numeric_paint.failure)
            self.assertEqual(on.controls(), off.controls())
            self.assertNotIn('unconfirmed_numbers', off.packets[-1]['reading_progress'])

    def test_disputes_are_assigned_to_their_actual_positions(self):
        other = dict(line_index=3, start=2, end=4)
        for first, second, masks in [('二十', '二十', MASK+[other]), ('二十', '六十', MASK),
                                     ('二十', '八十', MASK+[other]), ('十六', '二十', MASK+[other])]:
            r = Reading(self, middle=['剩余80箱，', '另有60件', '正在运输前往', '北方工厂。'])
            p = r.read(['剩余', first, '箱另有', second, '件正', '在运输', '前往', '北方', '工厂'])
            self.assertEqual(p['reading_progress']['cursor'], 32)
            self.assertEqual(p['reading_progress']['unconfirmed_numbers'], masks)
            p = r.read(REST[:7])
            self.assertEqual(p['reading_progress']['cursor'], 48)
            self.assertEqual(r.service.stop(r.sid)['reading_progress']['unconfirmed_numbers'], masks)
            self.assertIsNone(r.session.numeric_paint.failure)

    def test_native_run_only_withholds_known_mismatches(self):
        other = dict(line_index=3, start=2, end=4)
        for first, middle, second, masks in [
                ('八十', '箱另有', '十八', [other]),
                ('十六', '箱另有', '六十', MASK),
                ('二十', '箱另有', '十八', MASK+[other]),
                ('负十六', '箱另有', '十八', []),
                ('十六', '箱有', '十八', []),
                ('十六', '套另有', '十八', [])]:
            with self.subTest(first=first, middle=middle, second=second):
                r = Reading(self, middle=['剩余80箱，', '另有60件', '正在运输前往', '北方工厂。'])
                p = r.read(['剩余', first, middle, second, '件正', '在运输', '前往', '北方', '工厂'])
                self.assertEqual(p['reading_progress'].get('unconfirmed_numbers', []), masks)
                if masks:
                    self.assertFalse(r.session.numeric_paint.last['projected'])
                self.assertIsNone(r.session.numeric_paint.failure)

    def test_preceding_insertion_requires_anchor_and_no_change_in_polarity(self):
        for phrase, applies in [('剩余剩', True), ('剩余不', False), ('剩余严禁', False), ('余剩', False)]:
            for flag in (True, False):
                r = Reading(self, numeric_recovery_active=flag)
                p = r.read([phrase, '二十']+TAIL)
                self.assertEqual(p['reading_progress'].get('unconfirmed_numbers'),
                                 MASK if flag and applies else None, (phrase, flag))
                self.assertIsNone(r.session.numeric_paint.failure)

    def test_wrong_units_missing_words_and_unconfirmed_following_number(self):
        for delta in ('箱另有', '包另有', '箱有'):
            r = Reading(self, middle=['剩余80箱，', '另有60件', '正在运输前往', '北方工厂。'])
            p = r.read(['剩余', '二十', delta, '六'])
            self.assertNotIn('unconfirmed_numbers', p['reading_progress'])
            if delta != '箱另有':
                p = r.read(['十件', '正在', '运输', '前往'])
                self.assertEqual(r.session.numeric_paint.count, 0)
            self.assertIsNone(r.session.numeric_paint.failure)
