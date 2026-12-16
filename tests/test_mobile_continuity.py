"""Real split shapes with fresh IDs. No user audio or saved sessions required."""
import unittest
from unittest.mock import Mock, patch

from speech.funasr_web_v04310 import FunASRWebService, Session
from speech.mobile_continuity import MobileContinuity
from test_mobile_precision import Stream, cursor
from test_numeric_paint import VOICE, LOW


class Phone(Stream):
    def __init__(self, lines, guide=0, pos=0):
        with patch('test_mobile_precision.MobilePrecision', MobileContinuity):
            super().__init__(lines, guide, pos)


class TermSplits(unittest.TestCase):
    def test_select_and_reset(self):
        rows = ['语义分析', '售后服务']
        for rev, compact in ((14, True), (14, False), (16, True)):
            s = Session(rows, 0, dict(numericPaintVersion=1, followRevision=rev, compactRows=compact),
                        alignment_lines=rows)
            self.assertEqual(isinstance(s.mobile_follow, MobileContinuity), rev == 14 and compact)
            if s.mobile_follow:
                prior = s.mobile_follow
                s.reset_alignment(1)
                self.assertIsNot(s.mobile_follow, prior)
                self.assertIsNone(s.mobile_follow.preview)

    def test_first_pass_and_repeat(self):
        rows = ['精选金句，','规划分镜。','根据内容展开。']
        s = Phone(rows)
        s.send('', endpoint=True)
        seen = [s.send(t) for t in ('精','选京','剧规','划分镜')]
        self.assertEqual([cursor(p) for p in seen], [0, 2, 5, 8])
        self.assertEqual([p['presentation']['visible_index'] for p in seen], [0,0,1,1])
        self.assertTrue(all(p['recognition_pos'] == 0 for p in seen))
        s.send('', endpoint=True)
        for t in ('精', '选京', '剧', '规划', '分', '进'):
            self.assertEqual(cursor(s.send(t)), 8)
        self.assertEqual(cursor(s.send('根据')), 8)  # New post-pause prefix alone cannot resume.
        self.assertEqual(cursor(s.send('内容')), 12)

    def test_second_recitation_accepts_only_the_literal_next_words(self):
        for delta, expect in [('根据',10),('其他',8),('根',8),('两个',8)]:
            s = Phone(['精选金句，','规划分镜。','根据内容展开。'])
            for part in ['精','选京','剧规','划分镜']:
                s.send(part)
            s.send('',endpoint=True)
            for part in ['规划','分','进']:
                self.assertEqual(cursor(s.send(part)),8)
            self.assertEqual(cursor(s.send(delta)),expect,delta)

    def test_multiple_terms_and_cuts(self):
        for word, alt, next_row in [('精选金句', '精选京剧','规划分镜'), ('字幕校对','字墨校对','关键词提炼'),
                                    ('产品追溯','产品追诉','质量保障'),('语义段落','语意段落','提炼观点')]:
            for cut in range(1, len(alt)):
                for extra in range(1,4):
                    s = Phone([word, next_row])
                    s.send(alt[:cut])
                    p = s.send(alt[cut:]+next_row[:extra])
                    self.assertEqual(cursor(p),len(word)+extra,(word,cut,extra))
                    self.assertEqual(p['asr_delta'],alt[cut:]+next_row[:extra])
                    self.assertEqual(cursor(s.send(next_row[extra:])),len(word)+len(next_row))

    def test_unverified_or_wrong_next_prefix(self):
        for extra in ({'generation':1}, {'conflict':True}, {'local':True}, {'active':False},
                      {'rms':.002}, {'padding':1}, {'guard':True}, {'endpoint':True}):
            s = Phone(['精选金句', '规划分镜'])
            s.send('精选京')
            self.assertLess(cursor(s.send('剧规', **extra)),4,extra)
        for rows, final in ((['精选金句','规划分镜'],'剧错'),(['精选金句','规划分镜','精选京剧'],'剧规'),
                            (['精选金句','规划分镜','精选金句'],'剧规'),(['精选金句','二十分钟'],'剧二')):
            s = Phone(rows)
            s.send('精选京')
            self.assertLess(cursor(s.send(final)),4,(rows,final))
        for prefix in ['不要','取消','禁止','没有']:
            s = Phone(['精选金句', '规划分镜'])
            s.send(prefix+'精')
            s.send('选京')
            self.assertEqual(cursor(s.send('剧规')),0)
        s = Phone(['精选金句', '规划分镜'])
        self.assertEqual(cursor(s.send('精选京剧规')),2)  # M1.3 literal opening only.
        s.send('', endpoint=True)
        self.assertEqual(cursor(s.send('剧规')),2)


class Closing(unittest.TestCase):
    def session(self, final='见', enabled=True, middle='更好的', name='就省', feature='仪键',
                product='呈', rest='片让', rev=14, narrow=False):
        rows = ['把剪辑交给 AI。', 'JoySun 智能', '一键成片，', '让好内容被', '更好地看见。']
        aligned = [rows[0], ''.join(rows[1:3]), ''.join(rows[3:])]
        if narrow:
            rows[:1] = ['把剪辑', '交给 AI。']
        model = Mock()
        service = FunASRWebService(model_factory=lambda **kw: model, terminal_paint_active=enabled)
        self.addCleanup(service.close)
        sid = service.start(rows, capture=dict(numericPaintVersion=1, followRevision=rev,
                            compactRows=True), alignment_lines=aligned)['id']
        frames = []
        parts = ['把剪', '辑交给', 'a', 'i', '', '', name, '省智能', feature, product, '',
                 rest, '好内', '容被', middle, '看', '', '', '']
        for i, delta in enumerate(parts):
            model.generate.side_effect = lambda is_final, **kw: [
                {'text': (final if i == 16 else '') if is_final else delta}]
            for k in range(3):
                p = service.audio(sid, 3*i+k, LOW if i in [3,4,9,12,15,16,17,18] else VOICE)
                self.assertEqual(cursor(p), p['presentation']['cursor'])
            frames.append(p)
        return frames

    def test_terminal_glyph_separate_from_line(self):
        for narrow in (False, True):
            frames = self.session(narrow=narrow)
            self.assertEqual([cursor(f) for f in frames[-4:]], [28,29,29,29])
            before, end = frames[15:17]
            self.assertEqual(before['presentation']['visible_index'], 4+int(narrow))
            self.assertFalse(end['switched'])
            self.assertEqual(end['follow_recovery']['m14']['reason'], 'confirmed_last_glyph')
            self.assertEqual([e['asr_delta'] for e in end['asr_events']], ['', '见'])
            self.assertEqual(frames[-1]['reading_progress']['unconfirmed_spans'], [[9,15]])
            self.assertFalse(frames[-1]['reading_progress']['fresh'])
            self.assertEqual(frames[-1]['reading_progress']['raw_char_count'],6)
            self.assertTrue(all(0 <= y['display_line_index']-x['display_line_index'] <= 1
                                for x,y in zip(frames,frames[1:])))

    def test_no_end_fabrication(self):
        for options in (dict(final=''), dict(final='件'), dict(enabled=False), dict(rev=13)):
            frames = self.session(**options)
            self.assertLess(cursor(frames[-1]),29, options)
            self.assertFalse(any(f['follow_recovery'].get('m14',{}).get('reason') == 'confirmed_last_glyph'
                                 for f in frames))

    def test_last_pair_and_protected_numbers(self):
        from speech.phone_ending import _prefix_matches
        self.assertTrue(_prefix_matches('更好地看','更好的看'))
        for bad in ['更好不看','更好地见','想好地看','更好的看见']:
            self.assertFalse(_prefix_matches('更好地看',bad))
        self.assertFalse(_prefix_matches('五个设备','五个设备'))

    def test_unknown_name_is_never_painted_by_feature(self):
        for narrow in (False, True):
            frames = self.session(narrow=narrow)
            self.assertEqual([cursor(f) for f in frames[7:14]], [7,15,15,15,19,19,24])
            self.assertEqual([f['recognition_pos'] for f in frames[7:14]], [7]*6+[24])
            self.assertEqual(frames[8]['follow_recovery']['m14']['reason'], 'literal_feature_start')
            self.assertEqual(frames[11]['follow_recovery']['m14']['reason'], 'confirmed_feature')
            self.assertTrue(all(f['reading_progress']['unconfirmed_spans'] == [[9,15]]
                                for f in frames[8:]))

    def test_brand_recovery_needs_the_complete_feature_and_literal_continuation(self):
        for options in (dict(feature='二键'), dict(feature='1键'), dict(name='不是'),
                        dict(name='漏读3'), dict(feature='异见'), dict(feature='仪建')):
            frames = self.session(**options)
            self.assertEqual(cursor(frames[11]),7,options)
        for options in (dict(rest='片错'), dict(rest='片'), dict(product='城'), dict(rest='篇让')):
            frames = self.session(**options)
            self.assertEqual(cursor(frames[11]),15,options)
            self.assertEqual(frames[11]['reading_progress']['unconfirmed_spans'],[[9,15]])

    def test_unrelated_generation_and_ambiguous_brand(self):
        for bad in (dict(rms=.002), dict(generation=0), dict(local=True), dict(conflict=True),
                    dict(active=False), dict(endpoint=True), dict(padding=22)):
            s = Phone(['JoySun 智能', '一键成片，', '更多内容。'])
            s.send('', endpoint=True)
            s.send('就省')
            s.send('省智能')
            self.assertEqual(cursor(s.send('仪键', **bad)), 0, bad)
        s = Phone(['JoySun 智能', '一键成片，', 'ABC 智能', '一键成片。'])
        s.send('', endpoint=True)
        s.send('就省')
        s.send('省智能')
        self.assertEqual(cursor(s.send('仪键')),0)

    def test_gap_expiry_and_endpoint_cancel(self):
        for middle in (['呈','',''], ['呈',None], ['成','片','错']):
            s = Phone(['JoySun 智能', '一键成片，', '更多内容。'])
            s.send('',endpoint=True)
            s.send('就省')
            s.send('省智能')
            self.assertEqual(cursor(s.send('仪键')),8)
            for piece in middle:
                s.send(piece or '',endpoint=piece is None)
            self.assertEqual(cursor(s.send('片更')),8)


class Opening(unittest.TestCase):
    def test_only_verb_not_quantity(self):
        for line in ['录制一条两分钟的', '录制一段三小时', '录制一条八秒钟']:
            for lead, tail in [('如','制一'), ('如制','一')]:
                s = Phone([line,'口播视频。'])
                self.assertEqual(cursor(s.send(lead)),0)
                early = s.send(tail)
                self.assertEqual(early['reading_progress']['raw_char_count'],2)
                self.assertEqual(early['presentation']['visible_index'],0)
                self.assertEqual(early['recognition_pos'],0)
                self.assertEqual(early['reading_cursor'],0)
                self.assertEqual(early['asr_delta'],tail)
                self.assertEqual(cursor(s.send('', rms=0)),2)
                self.assertEqual(cursor(s.send(line[3:6],at=6)),6)

    def test_single_noisy_or_unrelated_observation(self):
        for opts in [dict(rms=.001),dict(conflict=True),dict(active=False),dict(endpoint=True),
                     dict(generation=1),dict(local=True),dict(guard=True,epoch=1),dict(hi=1)]:
            s = Phone(['录制一条两分钟的'])
            s.send('如')
            self.assertEqual(cursor(s.send('制一', **opts)),0, opts)
        for head,tail in [('独','自一'),('如','制'),('如','制二'),('如','制1'),('不','制一'),
                          ('如','制一段'),('如制一',''),('如','制一次')]:
            s = Phone(['录制一条两分钟的'])
            self.assertEqual(cursor(s.send(head)),0)
            self.assertEqual(cursor(s.send(tail)),0,(head,tail))
        for lines in [['录制一条短视频'],['录制一条两分钟','录制一条三分钟'],
                      ['录制一段五秒钟','如制作不当'],['录制一段三个月']]:
            s = Phone(lines)
            s.send('如')
            self.assertEqual(cursor(s.send('制一')),0)


class FeatureContinuation(unittest.TestCase):
    def replay(self, more):
        rows = ['把剪辑交给 AI。','JoySun 智能','一键成片，','让好内容被','更好地看见。']
        model = Mock()
        service = FunASRWebService(model_factory=lambda **kw: model)
        self.addCleanup(service.close)
        capture = dict(numericPaintVersion=1, followRevision=14, compactRows=True)
        sid = service.start(rows, capture=capture, alignment_lines=rows)['id']
        frames = []
        for i, part in enumerate(['把剪', '辑交给', 'AI', None, None, '就省', '省智能', '仪键']+more):
            model.generate.side_effect = lambda is_final, **kw: [{'text':'' if is_final else part or ''}]
            for k in range(3):
                p = service.audio(sid, i*3+k, LOW if part is None else VOICE)
            frames.append(p['reading_progress'])
        return frames

    def test_next_line_retains_the_overlap_even_without_a_native_commit(self):
        frames = self.replay(['呈片让','好内','容被','更好地','看见'])
        self.assertEqual([p['cursor'] for p in frames[-5:]], [19,22,24,27,29])
        self.assertEqual(frames[-1]['unconfirmed_spans'], [[9,15]])

    def test_confirm_only_exact_repeated_spelling(self):
        for spelling in [['JoySun'], ['Joy','Sun'], list('JoySun')]:
            frames = self.replay([None,None]+spelling+['智能','一键','成片'])
            self.assertEqual([p['cursor'] for p in frames if p['reset']], [13])
            self.assertNotIn('unconfirmed_spans', frames[-1])
            self.assertEqual(frames[-1]['cursor'],19)
        wrong = self.replay([None,None,'NotJoySun','智能','一键','成片'])
        self.assertEqual(wrong[-1]['unconfirmed_spans'], [[9,15]])
