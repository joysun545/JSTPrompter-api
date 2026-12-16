"""Exercise the authenticated service projection, including silence and resets."""
import unittest
from types import SimpleNamespace
from speech.funasr_web_v04310 import Session
from speech.mobile_precision import MobilePrecision
from speech.mobile_follow import MobileFollow
from speech.display_alignment_v04310 import DisplayLayout


class Stream:
    def __init__(self, lines, guide=0, pos=0):
        self.layout = DisplayLayout(lines, lines)
        self.mobile = MobilePrecision(self.layout, 0)
        self.pos, self.guide, self.seq, self.gen, self.transcript = pos, guide, -3, 0, ''
        self.send('')

    def send(self, delta, *, at=None, hi=None, rms=.025, endpoint=False, guard=False,
             generation=None, epoch=0, conflict=False, local=False, padding=0, active=True):
        self.seq += 3
        now = self.seq / 5
        changed = at is not None and at != self.pos
        if changed:
            self.pos = at
        kind = 'endpoint' if endpoint else 'window'
        self.transcript += delta
        e = dict(event_id=['demo', 0, self.gen if generation is None else generation, self.seq, kind],
                 asr_delta=delta, kind=kind, is_final=endpoint, padding_samples=padding,
                 captured_samples=9600-padding, input_samples=9600, window_rms=rms,
                 transcript=self.transcript, capture_time_sec=now)
        if endpoint:
            self.gen += 1
        base = dict(cursor=self.pos, epoch='demo:0:'+str(epoch), reset=guard,
                    advanced=changed, fresh=changed, source='committed' if changed else 'hold')
        frame = dict(visible_index=self.guide, cursor=self.pos, epoch=base['epoch'], action='base',
                     session_id='demo', seek_count=0)
        p = dict(seq=self.seq, presentation=frame, reading_progress=base, controller_tick=True, final=False,
                 capture_time_sec=now, asr_events=[e], asr_delta=delta, window_rms=rms, matcher_advanced=changed,
                 reading_cursor=self.pos, reading_advanced=changed, recognition_pos=self.pos if hi is None else hi, endpoint=endpoint,
                 controller_evidence_suppressed=endpoint, controller=dict(speech_active=active, fresh_match=False),
                 candidate={'start':self.pos}, follow_recovery={'following_local':local})
        self.mobile.publish(p, SimpleNamespace(numeric_conflicts=['number'] if conflict else []))
        assert p['presentation']['cursor'] == p['reading_progress']['cursor']
        assert p['asr_delta'] == delta
        return p


def cursor(p):
    return p['reading_progress']['cursor']


class TestPrecision(unittest.TestCase):
    def test_opt_in_and_clean_reset(self):
        rows = ['设备检验。', '质量追溯。']
        for rev, compact, expected in [(13, True, MobilePrecision), (12, True, MobileFollow),
                                       (13, False, type(None)), (17, True, type(None))]:
            session = Session(rows, 0, dict(numericPaintVersion=1, followRevision=rev, compactRows=compact),
                              alignment_lines=rows)
            session.reset_alignment(0)
            self.assertIs(type(session.mobile_follow), expected)
            if expected == MobilePrecision:
                session.mobile_follow.preview = {'cursor':4}
                session.reset_alignment(1)
                self.assertIsNone(session.mobile_follow.preview)
                self.assertIsNone(session.mobile_follow.boundary)

    def witness(self, suffix='达', start='介绍服务内容表达，', following='提供客户帮助。'):
        s = Stream([start, following])
        s.send('介绍服', at=3)
        s.send('务内容', at=6)
        s.guide = 1
        s.send('表', at=7, rms=0)
        self.assertEqual(cursor(s.send(suffix, hi=8, endpoint=True, rms=0)), 7)
        return s

    def test_witnessed_last_glyph_and_new_prefix_only(self):
        s = self.witness()
        self.assertEqual(cursor(s.send('', hi=8, rms=0)), 7)
        p = s.send('提供客', hi=8)
        self.assertEqual(cursor(p), 11)
        self.assertEqual(p['recognition_pos'], 8)
        self.assertEqual(p['presentation']['visible_index'], 1)
        self.assertEqual(p['follow_recovery']['m13']['reason'], 'literal_after_endpoint')
        self.assertEqual(cursor(s.send('', hi=8, rms=0)), 11)
        self.assertFalse(s.send('', hi=8)['reading_progress']['fresh'])
        self.assertEqual(cursor(s.send('户帮', at=13)), 13)
        self.assertIsNone(s.mobile.preview)

    def test_invalid_witness_never_triggers_fast_path(self):
        for opts in (dict(rms=.004), dict(active=False), dict(generation=0), dict(conflict=True),
                     dict(padding=40), dict(local=True), dict(hi=9), dict(guard=True,epoch=1)):
            s = self.witness()
            self.assertEqual(cursor(s.send('提供客', **dict({'hi':8}, **opts))), 7, opts)
        for delta in ('提', '供应', '提供二', '提供7', '提供别'):
            s = self.witness()
            self.assertEqual(cursor(s.send(delta, hi=8)), 7)
        s = self.witness(suffix='大')
        self.assertEqual(cursor(s.send('提供客', hi=8)), 7)
        s = self.witness()
        for _ in range(4):
            s.send('', rms=0, hi=8)
        self.assertEqual(cursor(s.send('提供客', hi=8)), 7)

    def test_do_not_invent_prefix_after_a_pause(self):
        for start, delta, length in [('这是个概念，','这是个盖',3), ('这是个概念，','这试个盖',0),
                                     ('购买五台，','购买五台',0), ('注意事项。','注意',0)]:
            s = Stream([start, '更多内容。'])
            s.send('', endpoint=True, rms=0)
            self.assertEqual(cursor(s.send(delta)), length)
        s = Stream(['按时供应，', '按时供货。'])
        s.send('', endpoint=True, rms=0)
        self.assertEqual(cursor(s.send('按时供')), 0)

    def test_old_generation_or_possible_echo(self):
        for delta in ('表达', '介绍'):
            s = self.witness(following=delta+'今天的内容。')
            self.assertEqual(cursor(s.send(delta, hi=8)), 7)
        s = Stream(['现在观察情况。'])
        s.send('', endpoint=True, rms=0)
        self.assertEqual(cursor(s.send('现在观察', generation=0)), 0)

    def test_opening_by_literal_and_by_context(self):
        s = Stream(['今天讨论效率。'])
        self.assertEqual(cursor(s.send('今天讨')), 3)
        self.assertEqual(cursor(s.send('论效', at=5)), 5)
        for script, head, tail, expect in (
                ('录制一条两分钟的', '独自', '一挑两', 2),
                ('录制一段三分钟的', '独自', '一段三', 2),
                ('录制一条三分钟的', '独自', '一挑两', 0),
                ('录制一条两分钟的', '独自', '一挑三', 0),
                ('录制一条两分钟的', '独自', '一挑', 0),
                ('录制一条两分钟的', '独自', '一段两', 0),
                ('录制一条两分钟的', '录音', '一挑两', 0),
                ('录制一条两分钟的', '独自', '1挑两', 0),
                ('录制一条两分钟的', '独自', '一挑2', 0),
                ('录制一条两公里的', '独自', '一挑两', 0)):
            s = Stream([script, '更多内容。'])
            self.assertEqual(cursor(s.send(head)), 0)
            p = s.send(tail)
            self.assertEqual(cursor(p), expect, (script,head,tail))
            self.assertEqual(p['reading_cursor'], 0)
            self.assertEqual(p['presentation']['visible_index'], 0)
            self.assertEqual(p['asr_delta'], tail)
            if expect:
                self.assertEqual(p['reading_progress']['raw_char_count'], 2)
                self.assertEqual(cursor(s.send('', rms=0)), 2)
                self.assertEqual(cursor(s.send('分钟', at=7)), 7)

    def test_opening_cannot_use_conflicting_or_stale_windows(self):
        for change in ({'rms':.003}, {'active':False}, {'conflict':True},
                       {'generation':1}, {'endpoint':True}, {'local':True}):
            s = Stream(['录制一条两分钟的'])
            s.send('独自')
            self.assertEqual(cursor(s.send('一挑两', **change)), 0)
        for extra in ['独自读书。', '录制一条短片。']:
            s = Stream(['录制一条两分钟的',extra])
            s.send('独自')
            self.assertEqual(cursor(s.send('一挑两')), 0)

    def test_variant_requires_directed_and_unique_multi_window_match(self):
        from speech.mobile_precision import _EDIT_TERMS
        for word, variants in _EDIT_TERMS.items():
            for alt in variants:
                for rows, expected in (([word], 4),([word, word+'的意义'],0),([word,alt],0)):
                    s = Stream(rows)
                    self.assertEqual(cursor(s.send(alt[:1])), 0)
                    self.assertEqual(cursor(s.send(alt[1:])), expected, (rows,alt))
                s = Stream(['开始介绍，', word], 1, 4)
                self.assertEqual(cursor(s.send(alt)), 4)
                s = Stream([alt])
                s.send(word[0])
                self.assertEqual(cursor(s.send(word[1:])), 0)

    def test_partial_term_and_gap_do_not_force_next_word(self):
        s = Stream(['提炼核心观点，','精选金句，','规划分镜。'], 1, 6)
        s.send('精',at=7)
        self.assertEqual(cursor(s.send('选精')), 7)
        self.assertEqual(cursor(s.send('剧')), 10)
        self.assertEqual(cursor(s.send('规划')), 10)
        self.assertEqual(cursor(s.send('分镜',at=14)), 14)
        s = Stream(['字幕校对，', '关键词提炼。'])
        s.send('', endpoint=True, rms=0)
        self.assertEqual(cursor(s.send('字墨校')),1)
        self.assertEqual(cursor(s.send('', rms=0)),1)
        self.assertEqual(cursor(s.send('对关',at=5)),5)
        for opts in ({'conflict':True}, {'endpoint':True}, {'rms':.001}):
            s = Stream(['精选金句，','规划分镜。'])
            s.send('精',at=1)
            self.assertEqual(cursor(s.send('选精',**opts)),1)
            self.assertEqual(cursor(s.send('剧')),1)


class TestNarrowRecovery(unittest.TestCase):
    def setup_read(self, rev=13, repeat=False, split=True):
        lines = ['前文示例，','调整布局，','根据内容的','逻辑关系，','接着继续阅读。']
        if repeat:
            lines.append('根据内容的逻辑关系。')
        alignment = lines[:2]+[''.join(lines[2:4])]+lines[4:] if split else lines
        session = Session(lines, 0, dict(numericPaintVersion=1, followRevision=rev,
                                         compactRows=True), alignment_lines=alignment)
        bridge, mobile = session.follow_bridge, session.mobile_follow
        bridge._following_local = True
        bridge.matcher.cursor = 21
        bridge.controller.speech_active = True
        mobile.mode, mobile.cursor, mobile.guide = 'forward', 15, 3
        for i, text in enumerate(('根', '据内容', '的逻辑')):
            bridge._observe(text, 'delta', str(i))
            if rev == 13:
                mobile.voiced.append(((0,0,2+3*i,'window'), text, .6*(i+1)))
        event = dict(event_id=[session.id,0,0,11,'window'],kind='window',is_final=False,
                     asr_delta='关',transcript='根据内容的逻辑关',capture_time_sec=2.4,
                     captured_samples=9600,input_samples=9600,padding_samples=0,window_rms=.0066)
        return bridge, mobile, event

    def test_split_can_only_complete_the_same_exact_semantic_prefix(self):
        for rev in [12,13]:
            bridge, mobile, event = self.setup_read(rev)
            bridge.update(None, 2.4, .009, inference_event=event)
            self.assertIsNone(bridge._split_end)
            self.assertEqual(bridge.matcher.cursor, 21)
            if rev == 13:
                self.assertEqual(bridge.reading_cursor, 16)
                self.assertEqual(bridge._candidate['support'], 8)
                self.assertEqual(bridge._candidate['row'], 3)
            else:
                self.assertNotEqual(bridge.reading_cursor, 16)

    def test_do_not_expand_on_repeats_other_sentences_or_stale_audio(self):
        for opts in ({'repeat':True}, {'split':False}):
            bridge, mobile, event = self.setup_read(**opts)
            self.assertIsNone(mobile.split_prefix(bridge, event, 2.4))
        bridge, mobile, event = self.setup_read()
        self.assertEqual(mobile.split_prefix(bridge, event, 2.4), 16)
        for change in (dict(asr_delta='错'), dict(asr_delta='二'), dict(window_rms=0),
                       dict(event_id=[event['event_id'][0],0,1,11,'window']),
                       dict(is_final=True), dict(padding_samples=2), dict(capture_time_sec=2.1),
                       dict(transcript='关')):
            self.assertIsNone(mobile.split_prefix(bridge, {**event, **change}, 2.4), change)
        mobile.gaps.append([0,1])
        self.assertIsNone(mobile.split_prefix(bridge, event, 2.4))
