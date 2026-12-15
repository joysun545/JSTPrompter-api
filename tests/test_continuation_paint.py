"""P9: suppress unconfirmed, ambiguous and stale clause recoveries."""
import unittest
from unittest.mock import Mock, patch

from speech.funasr_web_v04310 import FunASRWebService
from test_term_paint import END, INTRO, LOW, PREFIX, Reading, VOICE


class Session(Reading):
    def __init__(self, case, middle, *, modern=True, **flags):
        self.model = Mock()
        self.service = FunASRWebService(model_factory=lambda **kw: self.model, **flags)
        case.addCleanup(self.service.close)
        rows = PREFIX+middle+END
        capture = {'numericPaintVersion': 1} if modern else {}
        with patch('speech.funasr_web_v04310.secrets.token_hex', return_value='c'*32):
            self.sid = self.service.start(rows, alignment_lines=rows, capture=capture)['id']
        self.session = self.service.sessions[self.sid]
        self.packets = []
        self.send(*INTRO, '系统')


PARTICLE = ['发现明显异常时，', '员工可以通知主管。']
ECHO = ['大家讨论流程，', '因此，', '周末进行检查。']


class ContinuationPaintTests(unittest.TestCase):
    def test_only_the_confirmed_suffix_advances_paint_without_changing_control(self):
        for rows, before, chunks, after, kind in (
                (PARTICLE, ['发现', '明显', '异常'], ['员工可'], ['以通知', '主管'], 'clause_particle'),
                (ECHO, ['大家', '讨论', '流程', '因此'], ['此末末', '进行'], ['检查'], 'boundary_echo')):
            with self.subTest(kind=kind):
                on, off = Session(self, rows), Session(self, rows, continuation_active=False)
                for r in (on, off):
                    held = r.send(*before)['reading_cursor']
                    for chunk in ['']+chunks[:-1]:
                        self.assertEqual(r.send(chunk)['reading_progress']['cursor'], held)
                    p = r.send(chunks[-1])
                    self.assertEqual(p['reading_cursor'], held)
                    self.assertEqual(r.session.follow_bridge.last_reading_progress['cursor'], held)
                    self.assertEqual(r.service.audio(r.sid, p['seq'], VOICE), p)
                    progress = p['reading_progress']
                    self.assertEqual(progress['cursor'], held+4 if r is on else held)
                    self.assertEqual(progress['cursor'], p['presentation']['cursor'])
                    self.assertEqual(progress, p['asr_events'][0]['follow_input']['reading_progress'])
                    self.assertEqual(progress, p['follow_recovery']['reading_progress'])
                    if r is on:
                        self.assertEqual(p['follow_recovery']['continuation_paint']['last_application']['kind'], kind)
                        self.assertEqual(p['follow_recovery']['term_paint']['applied_count'], 0)
                    r.send(*after)
                    self.assertIsNone(r.session.continuation_paint.visible)
                    self.assertIsNone(r.session.continuation_paint.failure)
                    cursors = [pkt['reading_progress']['cursor'] for pkt in r.packets]
                    self.assertEqual(cursors, sorted(cursors))
                self.assertEqual(on.control(), off.control())

    def test_refuse_content_word_negation_number_code_wrong_word_or_duplicate(self):
        for word, tail, heard, extra in (
                ('发现明显异常物，', PARTICLE[1], '员工可', []),
                ('发现明显异常不，', PARTICLE[1], '员工可', []),
                ('发现明显异常时', PARTICLE[1], '员工可', []),
                (PARTICLE[0], '员工可领80台。', '员工可', []),
                (PARTICLE[0], '员工可领BOM。', '员工可', []),
                (PARTICLE[0], PARTICLE[1], '员工不', []),
                (PARTICLE[0], PARTICLE[1], '员工', []),
                (PARTICLE[0], PARTICLE[1], '员工可', ['员工可正常离开。']),
                (PARTICLE[0], PARTICLE[1], '员工可', ['发现明显异常后立即通报。'])):
            with self.subTest(word=word, tail=tail, heard=heard, extra=extra):
                r = Session(self, [word, tail]+extra)
                r.send('发现', '明显', '异常', '', heard)
                self.assertEqual(r.session.continuation_paint.count, 0)
                self.assertIsNone(r.session.continuation_paint.failure)

    def test_never_infer_a_lexical_or_duration_ending(self):
        for line in ('会议预计半小时', '请确认是否超时', '后台启动倒计时',
                     '请检查软件延时', '完成采购的目的', '仔细检查各工时'):
            with self.subTest(line=line):
                r = Session(self, [line+'，', PARTICLE[1]])
                r.send(line[:2], line[2:4], line[4:6], '', '员工可')
                self.assertEqual(r.session.continuation_paint.count, 0)
                self.assertIsNone(r.session.continuation_paint.failure)

    def test_echo_requires_both_repetitions_and_an_independent_continuation(self):
        for phrase, chunks in (
                ('未末进行检查。', ['此末末', '进行']),
                ('周末进行检查。', ['此末末进行']),
                ('周末进行检查。', ['此末末', '进型']),
                ('周末进行检查。', ['去末末', '进行']),
                ('周末进行检查。', ['此本末', '进行']),
                ('周末进行检查。', ['此末末', '', '进行'])):
            with self.subTest(phrase=phrase, chunks=chunks):
                r = Session(self, ECHO[:-1]+[phrase])
                r.send('大家', '讨论', '流程', '因此', '', *chunks)
                self.assertEqual(r.session.continuation_paint.count, 0)
                self.assertIsNone(r.session.continuation_paint.failure)

    def test_legacy_pause_old_evidence_and_failed_projection_fall_back(self):
        for mode in ('legacy', 'low', 'low_tail', 'pause', 'extra', 'seek', 'failure', 'stop'):
            with self.subTest(mode=mode):
                r = Session(self, PARTICLE, modern=mode != 'legacy')
                r.send('发现', '明显', '异常')
                r.send('', pcm=LOW if mode in ('low', 'pause') else VOICE)
                if mode == 'seek':
                    r.service.seek(r.sid, 0)
                if mode in ('pause', 'extra'):
                    r.send('', pcm=LOW if mode == 'pause' else VOICE)
                if mode == 'failure':
                    with patch('speech.continuation_paint._prove', side_effect=ValueError):
                        r.send('员工可')
                elif mode == 'stop':
                    r.service.stop(r.sid)
                else:
                    r.send('员工可', pcm=LOW if mode == 'low_tail' else VOICE)
                self.assertEqual(r.session.continuation_paint.count, 0)
                self.assertEqual(r.session.continuation_paint.failure, 'ValueError' if mode == 'failure' else None)
