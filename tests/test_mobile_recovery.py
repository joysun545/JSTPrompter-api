import unittest
from unittest.mock import patch

from speech.mobile_recovery import MobileRecovery
from test_mobile_precision import Stream, cursor


class Phone(Stream):
    def __init__(self, lines, guide=0, pos=0):
        with patch('test_mobile_precision.MobilePrecision', MobileRecovery):
            super().__init__(lines, guide, pos)


class TestRecovery(unittest.TestCase):
    def test_live_term_repeats(self):
        rows = ['精选金句，', '规划分镜。', '根据内容展开。']
        s = Phone(rows)
        seen = [cursor(s.send(token)) for token in ('金句','精选','金句','精选','金句','规划','分镜','根据')]
        self.assertEqual(seen, [0,0,4,4,4,6,8,10])
        s = Phone(rows)
        s.send('精选')
        s.send('',endpoint=True)
        self.assertEqual(cursor(s.send('金句')),2)
        self.assertEqual(cursor(s.send('精选')),2)
        self.assertEqual(cursor(s.send('金句')),4)

    def test_stale_weak_reset_negation_or_conflicting_terms(self):
        for opt in ({'rms':.005}, {'conflict':True}, {'guard':True}, {'padding':40},
                    {'generation':3}, {'active':False}):
            s = Phone(['精选金句，','规划分镜。'])
            before = cursor(s.send('精选'))
            self.assertEqual(cursor(s.send('金句',**opt)),0 if opt.get("guard") else before,opt)
        for rows,left in ((['精选金句','再次精选金句'],'精选'),(['精选金句'],'不要精选'),
                          (['向前走','精选金句'],'精选')):
            s = Phone(rows)
            s.send(left)
            self.assertEqual(cursor(s.send('金句')),0)

    def test_variant_with_right_context_only(self):
        for lead in ('简','剪'):
            s = Phone(['剪辑却可能花上','几个小时'])
            s.send(lead,rms=.008)
            self.assertEqual(cursor(s.send('记缺')),0)
            p = s.send('可能')
            self.assertEqual(cursor(p),5)
            self.assertEqual(p['recognition_pos'],0)
            self.assertEqual(cursor(s.send('花上',at=7)),7)
        for first,second,third in [('简','记缺','不可能'),('不简','记缺','可能'),
                                   ('简','记缺','可'),('减','记缺','可能')]:
            s = Phone(['剪辑却可能花上','几个小时'])
            s.send(first)
            s.send(second)
            self.assertEqual(cursor(s.send(third)),0)

    def test_echo_only_at_row_start(self):
        for echo,want in [('到广',7),('到不',4),('到两',4),('到钱',4)]:
            s = Phone(['商业推广','到产品介绍'],guide=1,pos=4)
            s.send('推广')
            s.send(echo)
            self.assertEqual(cursor(s.send('产品')),want)
            self.assertEqual(cursor(s.send('介绍',at=9)),9)

    def test_endpoint_term_needs_new_live_prefix(self):
        for suffix,want in [('根据内',11),('根据',7),('不根据',7),('根据的',7)]:
            s = Phone(['精选金句','规划分镜','根据内容展开'])
            for token in ('精选','金句','规','划分'):
                s.send(token)
            self.assertEqual(cursor(s.send('进',endpoint=True)),7)
            self.assertEqual(cursor(s.send(suffix)),want,suffix)

    def test_long_row_turn_needs_committed_unique_prefix(self):
        for token, trusted, expected in [('动态呈', True, 1), ('动态', True, 0),
                                         ('动态呈',False,0), ('动态成',True,0)]:
            s = Phone(['根据内容的逻辑关系','动态呈现关键词卡片'], pos=9)
            def authorized(packet, matched):
                packet['reading_advanced'] = packet['matcher_advanced']
                packet['controller'].update(fresh_match=True, trusted_match=trusted, pause_duration_sec=0)
                return MobileRecovery.publish(s.mobile,packet,matched)
            with patch.object(s.mobile,'publish',authorized):
                p = s.send(token, at=9+len(token))
            self.assertEqual(p['presentation']['visible_index'],expected)
            self.assertEqual(cursor(p),9+len(token))
