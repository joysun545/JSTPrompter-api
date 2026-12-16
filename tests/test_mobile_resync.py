import unittest
from unittest.mock import patch
from speech.mobile_resync import MobileResync
from speech.funasr_web_v04310 import Session
from test_mobile_precision import Stream, cursor


class Phone(Stream):
    def __init__(self, lines, guide=0, pos=0):
        with patch('test_mobile_precision.MobilePrecision', MobileResync):
            super().__init__(lines, guide, pos)


class ResyncTests(unittest.TestCase):
    def test_local_resume_with_a_visible_gap(self):
        lines = ['沿着大道，','走到路口。','转身看向远方。','天色渐暗。']
        phone = Phone(lines, pos=2)
        for token in ['临时','插话','转身','看向']:
            self.assertEqual(cursor(phone.send(token)),2)
        p = phone.send('远方')
        self.assertEqual((cursor(p),p['recognition_pos'],p['presentation']['visible_index']),(14,2,2))
        self.assertEqual(p['reading_progress']['unconfirmed_spans'],[[2,10]])
        self.assertEqual(p['follow_recovery']['m16']['reason'],'verified_live_anchor')
        self.assertEqual(cursor(phone.send('天色')),16)
        self.assertEqual(cursor(phone.send('',endpoint=True)),16)

    def test_unsafe_anchor(self):
        for gap,extra,prefix,kw in [
                ('走到路口','转身看向远方','插话',{}),('型号七','天色','插话',{}),
                ('切勿跨越','其他','插话',{}),('走到路口','天色','不要',{}),
                ('走到路口','天色','插话',{'guard': True}),('走到路口','天色','插话',{'rms': .002}),
                ('走到路口','天色','插话',{'endpoint': True}),('走到路口','天色','插话',{'generation':1}),
                ('走到路口','天色','插话',{'conflict':True}),('走到路口','天色','插话',{'active':False})]:
            phone=Phone(['沿着大道',gap,'转身看向远方',extra],pos=2)
            for token in ['临时',prefix,'转身','看向']:
                phone.send(token)
            self.assertEqual(cursor(phone.send('远方',**kw)),2,(gap,extra,prefix,kw))

    def test_revision_and_seek(self):
        lines=['沿着大道','走到路口','转身看向远方']
        for rev, compact in ((15,True),(16,True),(16,False),(17,True)):
            session=Session(lines,0,dict(numericPaintVersion=1,followRevision=rev,compactRows=compact),lines)
            self.assertEqual(isinstance(session.mobile_follow,MobileResync),rev==16 and compact)
            if rev==16 and compact:
                old=session.mobile_follow
                session.reset_alignment(1)
                self.assertIsNot(old,session.mobile_follow)
                self.assertFalse(session.mobile_follow.gaps)


class RepeatTests(unittest.TestCase):
    def test_near_repeat_is_not_rewind_or_silent_advance(self):
        rows=['你说得快','它就跟得快','你放慢语速','它就放慢节奏','你停下来思考']
        for second, fourth in [('说的','快他就'),('说得','快它就')]:
            phone=Phone(rows,guide=2,pos=10)
            phone.send('',endpoint=True)
            for token in ('你',second,fourth):
                p=phone.send(token)
                self.assertEqual(cursor(p),10)
                self.assertFalse(p['reading_progress']['reset'])
            self.assertEqual(p['follow_recovery']['m16']['reason'],'recent_phrase_repeat')
            self.assertEqual(cursor(phone.send('',endpoint=True)),10)
            self.assertEqual(cursor(phone.send('放慢',at=12)),12)

    def test_distant_repeat_can_rewind(self):
        rows=['港口作业时间','海边落霞','风吹芦花','照亮船头','驾驶员交接班','清点机舱物资']
        phone=Phone(rows,guide=5,pos=27)
        phone.send('',endpoint=True)
        for t in ['港口','作业','时间']:
            p=phone.send(t)
        self.assertTrue(p['reading_progress']['reset'])
        self.assertEqual(cursor(p),6)
        self.assertEqual(p['follow_recovery']['m16']['reason'],'unique_reread')

    def test_after_multiple_repetitions_leave_skipped_text_unpainted(self):
        rows=['你说得快','它就跟得快','你放慢语速','它就放慢节奏','你停下来思考','它也会耐心等待']
        phone=Phone(rows,guide=2,pos=10)
        for _ in range(2):
            phone.send('',endpoint=True)
            for token in ('你','说得','快它就','跟得快'):
                self.assertEqual(cursor(phone.send(token)),10)
        phone.send('奏你')
        phone.send('停下来')
        p=phone.send('思',at=25)
        self.assertEqual(p['reading_progress']['unconfirmed_spans'],[[10,19]])
        self.assertEqual(p['presentation']['visible_index'],4)
        phone.send('考',at=26)
        p=phone.send('它也会',at=29)
        self.assertEqual(p['presentation']['visible_index'],5)
        self.assertEqual(p['reading_progress']['unconfirmed_spans'],[[10,19]])

    def test_shortcut_after_repeat_cannot_confirm_unsupported_text(self):
        rows=['你说得快','它就跟得快','你放慢语速','它就放慢节奏','你停下来思考','它也会耐心等待']
        for first,volume,extra in [('不能你',.03,[]),('奏你',.001,[]),('奏你',.03,['你停下来思考'])]:
            phone=Phone(rows+extra,guide=2,pos=10)
            phone.send('',endpoint=True)
            for token in ('你','说得','快它就','跟得快'):
                phone.send(token)
            phone.send(first)
            phone.send('停下来')
            p=phone.send('思',at=25,rms=volume)
            self.assertEqual(p['reading_progress']['unconfirmed_spans'],[[10,25]])
