"""Deterministic, independent mobile windows; no production microphone required."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from speech.funasr_web_v04310 import FunASRWebService
from speech.display_alignment_v04310 import DisplayLayout
from speech.mobile_follow import MobileFollow

ROWS = ['开始测试语音，', '配件状态，', '核对生产日期，', '包装检查，', '最后确认出厂。']
OPTIONS = {'numericPaintVersion': 1, 'followRevision': 12, 'compactRows': True}


class Probe:
    def __init__(self, rows=ROWS, index=0):
        self.layout = DisplayLayout(rows, rows)
        self.mobile = MobileFollow(self.layout, index)
        self.seq = 0
        self.guide = index
        self.local = True
        self.at = self.layout.ends[index]
        self.step('')

    def step(self, delta, *, hi=None, level=.03, ep=False, conflict=False, fresh=False):
        self.seq += 3
        time = self.seq/5
        event = dict(event_id=['sample', 0, 0, self.seq, 'endpoint' if ep else 'window'],
                     kind='endpoint' if ep else 'window', is_final=ep, padding_samples=0,
                     window_rms=level, asr_delta=delta)
        base = dict(epoch='sample:0:0', cursor=self.at, advanced=fresh, fresh=fresh, reset=False, source='committed')
        wire = dict(visible_index=self.guide, cursor=self.at, epoch=base['epoch'])
        packet = dict(seq=self.seq, asr_delta=delta, presentation=wire, reading_progress=base,
                      reading_cursor=self.at, reading_advanced=fresh, controller_tick=True, final=False,
                      controller=dict(speech_active=True, fresh_match=fresh, trusted_match=fresh,
                                      pause_duration_sec=0.),
                      asr_events=[event], endpoint=ep, controller_evidence_suppressed=ep,
                      candidate={'start':self.at}, follow_recovery={'following_local': self.local},
                      capture_time_sec=time, window_rms=level, recognition_pos=hi or self.at,
                      matcher_advanced=hi is not None)
        result = SimpleNamespace(controller_confidence=.99, controller_evidence_chars=8,
                                 numeric_conflicts=['conflict'] if conflict else [])
        self.mobile.publish(packet, result)
        return packet


class MobileFollowTests(unittest.TestCase):
    def test_unique_span_only_and_fresh_reread(self):
        s = Probe()
        s.step('核对')
        s.step('生产')
        p = s.step('日期', hi=16)
        self.assertEqual(p['presentation']['visible_index'], 2)
        self.assertEqual(p['reading_progress']['unconfirmed_spans'], [[7, 12]])
        self.assertEqual(p['reading_progress']['cursor'], 16)
        self.assertEqual(s.step('包装', ep=True, hi=18)['reading_progress']['cursor'], 16)
        s.step('开始')
        p = s.step('测试')
        self.assertEqual(p['reading_progress']['cursor'], 16)
        p = s.step('语音')
        self.assertEqual(p['presentation']['action'], 'epoch_reset')
        self.assertEqual(p['presentation']['visible_index'], 0)
        self.assertTrue(p['reading_progress']['reset'])
        self.assertEqual(p['reading_progress']['epoch'], 'sample:0:1')
        self.assertNotIn('unconfirmed_spans', p['reading_progress'])
        self.assertEqual(s.step('')['reading_progress']['cursor'], 6)

    def test_no_jump_for_single_window_duplicates_numbers_conflict_or_silence(self):
        for key in ('one', 'repeat', 'number', 'conflict', 'quiet', 'boundary', 'stale', 'no_local'):
            with self.subTest(key):
                rows = list(ROWS)
                if key == 'repeat':
                    rows.append(rows[2])
                if key == 'number':
                    rows[1] = '配件15套，'
                s = Probe(rows)
                s.local = key != 'no_local'
                s.step('' if key == 'one' else '核对', level=0 if key == 'quiet' else .04)
                s.step('' if key == 'one' else '生产', level=0 if key == 'quiet' else .04,
                       ep=key == 'boundary')
                p = s.step('核对生产日期' if key == 'one' else '日期', conflict=key == 'conflict',
                           level=0 if key == 'quiet' else .04, hi=None if key == 'stale' else s.layout.ends[2])
                self.assertEqual(p['reading_progress']['cursor'], 6)
                self.assertEqual(p['presentation']['visible_index'], 0)

    def test_session_gate_retry_seek_and_export(self):
        for changes in ({}, {'compactRows':False}, {'followRevision':11}, {'numericPaintVersion':0}):
            service = FunASRWebService(model_factory=lambda **kw: Mock())
            self.addCleanup(service.close)
            sid = service.start(ROWS, capture={**OPTIONS, **changes}, alignment_lines=ROWS)['id']
            s = service.sessions[sid]
            before = s.mobile_follow
            self.assertEqual(before is None, bool(changes))
            p = service.audio(sid, 0, bytes(6400))
            self.assertEqual('m12' in p['follow_recovery'], not changes)
            self.assertEqual(service.audio(sid, 0, bytes(6400)), p)
            service.seek(sid, 2)
            if before:
                self.assertIsNot(before, s.mobile_follow)
                self.assertEqual(s.mobile_follow.start, 2)
                self.assertFalse(s.mobile_follow.windows)
                self.assertFalse(s.mobile_follow.gaps)

    def test_whole_term_has_contributing_windows_and_a_unique_target(self):
        for name, wanted in (('complete',10), ('one',6), ('duplicate',6),
                             ('conflict',6), ('other',6), ('literal_elsewhere',6)):
            with self.subTest(name):
                rows = [ROWS[0], '规划分镜，', ROWS[2]]
                if name == 'duplicate':
                    rows.append('规划分镜。')
                if name == 'literal_elsewhere':
                    rows.append('规划分进。')
                s = Probe(rows)
                s.step('' if name == 'one' else '规')
                self.assertEqual(s.step('' if name == 'one' else '划分')['reading_cursor'], 6)
                p = s.step('规划分进' if name == 'one' else '退' if name == 'other' else '进',
                           conflict=name == 'conflict')
                self.assertEqual(p['reading_cursor'], wanted)
                self.assertEqual(p['recognition_pos'], 6)

    def test_boundary_holds_until_live_confirmation_and_expires(self):
        for steps in (0, 7):
            s = Probe([ROWS[0], '规划分镜。', '通过故事讲述。'])
            s.step('规')
            s.step('划分')
            p = s.step('进', ep=True)
            self.assertEqual(p['reading_cursor'], 6)
            for _ in range(steps):
                self.assertEqual(s.step('')['reading_cursor'], 6)
            self.assertEqual(s.step('通过')['reading_cursor'], 6)
            self.assertEqual(s.step('故事')['reading_cursor'], 6 if steps else 14)

    def test_mixed_name_and_keyword_are_not_interchangeable(self):
        for brand, heard, digit, expected in (
                ('Demo','demo','一',14), ('Demo','other','一',14),
                ('Demo','other','二',6), ('Demo','other','1',6), ('Run24','run','一',6)):
            with self.subTest(brand=brand, heard=heard, digit=digit):
                s = Probe([ROWS[0], brand+' 智能', '一键成片。'])
                s.step(heard)
                s.step('智冷'+digit)
                p = s.step('键')
                self.assertEqual(p['reading_cursor'],expected)
                self.assertEqual(p['reading_progress'].get('unconfirmed_spans'),
                                 [[7,12]] if expected==14 and heard=='other' else None)
                self.assertEqual(p['recognition_pos'],6)

    def test_variant_inventory_direction_and_isolation(self):
        from speech.mobile_terms import VARIANTS, term_at
        for expected, variants in VARIANTS.items():
            for heard in variants:
                with self.subTest(phrase=heard):
                    self.assertEqual(term_at(expected,0,heard,lambda n: True),len(expected))
                    self.assertIsNone(term_at(heard,0,expected,lambda n: True))
                    self.assertIsNone(term_at(expected,0,heard[-2:],lambda n: True))
                    self.assertIsNone(term_at('10'+expected,0,heard,lambda n: True))
                    self.assertIsNone(term_at(expected,0,heard,lambda n: False))

    def test_repeated_short_phrase_cannot_spend_a_window_twice(self):
        s = Probe([ROWS[0], '规划分镜，', '配件配件核验。'])
        positions = [s.step(w)['reading_progress']['cursor'] for w in ('规','划分','进','配件','核验')]
        self.assertEqual(positions, [6,6,10,12,12])
        self.assertEqual(s.step('配件')['reading_progress']['cursor'],14)
        self.assertEqual(s.step('核验')['reading_progress']['cursor'],16)

    def test_conflicting_window_not_reused_or_allowed_to_turn(self):
        s = Probe()
        s.step('核对')
        s.step('生产', conflict=True)
        self.assertEqual(s.step('日期', hi=16)['reading_progress']['cursor'],6)
        s = Probe()
        s.step('核对')
        s.step('生产')
        self.assertEqual(s.step('日期', hi=16,level=0)['reading_progress']['cursor'],6)

    def test_short_row_pacing_needs_trusted_fresh_ordinary_prefix(self):
        for key in ('trusted','quiet','endpoint','conflict','local','ambiguous','quantity','ordinal','later_count'):
            with self.subTest(key):
                rows = [ROWS[0], '核对批次，', '操作完毕。']
                if key == 'ambiguous':
                    rows.append('核对记录。')
                if key == 'quantity':
                    rows[1] = '12箱物料，'
                if key == 'ordinal':
                    rows[0] = '第二个仓库中，'
                if key == 'later_count':
                    rows[1] = '核对一批，'
                s = Probe(rows)
                s.local = key == 'local'
                s.at = 8
                packet = s.step('12' if key=='quantity' else '核对', hi=8, fresh=True,
                                ep=key=='endpoint',level=0 if key=='quiet' else .02,conflict=key=='conflict')
                self.assertEqual(packet['presentation']['visible_index'],int(key=='trusted'))
                self.assertEqual(packet['reading_progress']['cursor'],8)
                self.assertEqual(packet['recognition_pos'],8)

    def test_spelled_brand_returns_control_and_reaches_last_character(self):
        s = Probe([ROWS[0], 'Demo 智能', '一键成片。','播放完毕。'])
        s.step('other')
        s.step('智冷一')
        p = s.step('键')
        self.assertEqual(p['reading_progress']['unconfirmed_spans'], [[7,12]])
        s.step('', ep=True)
        s.step('d')
        s.step('em')
        s.guide, s.at = 1, 10
        p = s.step('o',fresh=True,hi=10)
        self.assertTrue(p['presentation']['reset'])
        self.assertNotIn('unconfirmed_spans',p['reading_progress'])
        s.at, s.guide = 14,2
        self.assertEqual(s.step('智能一键', fresh=True, hi=14)['reading_progress']['cursor'], 14)
        s.at, s.guide = 20,3
        p = s.step('成片播放完毕', fresh=True, hi=20)
        self.assertEqual(p['reading_progress']['cursor'],20)
        self.assertEqual(p['presentation']['visible_index'],3)

    def test_no_alias_across_conflict(self):
        s = Probe([ROWS[0], '规划分镜，', '产品名称推荐短语。'])
        s.step('规')
        s.step('划分',conflict=True)
        self.assertEqual(s.step('进')['reading_progress']['cursor'],6)
