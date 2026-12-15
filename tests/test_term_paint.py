"""Real speech pipeline, controlled windows, no model download or microphone."""
import os
import unittest
from unittest.mock import Mock, patch

from server import make_service
from speech.funasr_web_v04310 import FunASRWebService
from speech.term_paint import _term

VOICE = (1450).to_bytes(2, 'little') * 3200
LOW = (35).to_bytes(2, 'little') * 3200
INTRO = ['每件', '产品', '都能', '溯源', '智慧', '仓储']
PREFIX = ['每件产品都能溯源，', '智慧仓储系统，']
END = ['防止串货和混淆。', '仓库信息统一管理。']


class Reading:
    def __init__(self, case, word='采用一物一码，', *, enabled=True, extra=()):
        self.model = Mock()
        self.service = FunASRWebService(model_factory=lambda **kw: self.model, term_paint_active=enabled)
        case.addCleanup(self.service.close)
        rows = PREFIX+[word]+END+list(extra)
        with patch('speech.funasr_web_v04310.secrets.token_hex', return_value='c'*32):
            self.sid = self.service.start(rows, alignment_lines=rows, capture={'numericPaintVersion': 1})['id']
        self.session = self.service.sessions[self.sid]
        self.packets = []
        self.send(*INTRO)

    def send(self, *deltas, pcm=VOICE):
        for delta in deltas:
            self.model.generate.side_effect = lambda is_final, **kw: [{'text': '' if is_final else delta}]
            for _ in range(3):
                self.packets.append(self.service.audio(self.sid, self.session.seq, pcm))
        return self.packets[-1]

    def control(self):
        fields = ('reading_cursor', 'controller', 'transcript', 'alignment_transcript',
                  'matcher_evidence_chars', 'candidate', 'committed', 'endpoint', 'final')
        return [(tuple(p[k] for k in fields), {k: v for k, v in p['presentation'].items() if k != 'cursor'})
                for p in self.packets]


class TermPaintTests(unittest.TestCase):
    def test_only_complete_term_with_literal_continuation_and_no_guide_movement(self):
        for noun in ('物', '机', '车'):
            with self.subTest(noun=noun):
                word = '采用一'+noun+'一码，'
                on, off = Reading(self, word), Reading(self, word, enabled=False)
                for r in (on, off):
                    anchor = r.send('系统采')
                    p = r.send('用宜'+noun, '已')
                    self.assertEqual(p['reading_progress']['cursor'], anchor['reading_cursor'])
                    p = r.send('码防')
                    self.assertEqual(p['reading_cursor'], 15)
                    self.assertEqual(p['reading_progress']['cursor'], 20 if r is on else 15)
                    self.assertEqual(r.session.follow_bridge.last_reading_progress['cursor'], 15)
                    self.assertEqual(p['presentation']['cursor'], p['reading_progress']['cursor'])
                    self.assertEqual(p['asr_events'][-1]['follow_input']['reading_progress'], p['reading_progress'])
                    self.assertEqual(p['follow_recovery']['reading_progress'], p['reading_progress'])
                    self.assertEqual(r.service.audio(r.sid, p['seq'], VOICE), p)
                    if r is on:
                        self.assertEqual(p['follow_recovery']['term_paint']['applied_count'], 1)
                        self.assertEqual(p['reading_progress']['raw_char_count'], 0)
                    self.assertIn('宜'+noun+'已码', p['transcript'])
                    p = r.send('止串', '货和', '混淆')
                    self.assertEqual(p['reading_progress']['cursor'], 27)
                    cursors = [p['reading_progress']['cursor'] for p in r.packets]
                    self.assertEqual(sorted(cursors), cursors)
                self.assertEqual(on.control(), off.control())

    def test_whole_word_only_and_recover_past_the_boundary(self):
        for word, heard in [('召回', '召毁'), ('追溯', '追塑'), ('设备激活', '设备集火')]:
            with self.subTest(word=word):
                r = Reading(self, '完成品质'+word+'，')
                p = r.send('系统', '完成', '品质'+heard[:1], heard[1:]+'防', '止串')
                diag = p['follow_recovery']['term_paint']
                self.assertIsNone(diag['failure'])
                self.assertGreater(diag['applied_count'], 0)
                self.assertGreater(p['reading_progress']['cursor'], p['reading_cursor'])
                self.assertIn(heard, p['transcript'])
                self.assertEqual(r.send('货和', '混淆')['reading_progress']['cursor'], 25+len(word))

    def test_literal_numbers_models_negations_and_partial_terms_keep_existing_rules(self):
        self.assertIsNotNone(_term('完成设备激活数量', '完成设备集合数量'))
        for raw, heard in [
                ('完成设备激活后的', '完成设备集合后的'),
                ('仓储系统一物一码', '仓储系统宜物已码'),
                ('仓储系统一物一码防', '仓储系统宜物二码防'),
                ('仓储系统1物1码防', '仓储系统宜物已码防'),
                ('仓储系统一物一码防', '仓储系统1物1码防'),
                ('仓储系统一物一码防', '仓储系统一物一码防'),
                ('仓储系统一物一码防', '仓储系统宜物已码不'),
                ('仓储系统一物一码防', '仓储系统宜物已码'),
                ('仓储系统一物，一码防', '仓储系统宜物已码防'),
                ('仓储系统一台机器防', '仓储系统宜台机器防'),
                ('仓储型号一物一码防', '仓储型号宜物已码防'),
                ('型号A2召回防', '型号A2召毁防'),
                ('仓储系统召回80台', '仓储系统召毁80台'),
                ('仓储系统不召回防', '仓储系统要召毁防'),
                ('仓储系统追诉防', '仓储系统追溯防')]:
            self.assertIsNone(_term(raw, heard), raw)

    def test_low_volume_empty_windows_ambiguity_and_seek_cannot_supply_proof(self):
        for mode in ('low', 'empty', 'seek', 'ambiguous', 'wrong'):
            with self.subTest(mode=mode):
                extra = PREFIX+['采用一物一码，']+END if mode == 'ambiguous' else []
                r = Reading(self, extra=extra)
                r.send('系统采', '用宜物')
                if mode == 'empty':
                    r.send('')
                elif mode == 'seek':
                    r.service.seek(r.sid, 0)
                r.send('已', pcm=LOW if mode == 'low' else VOICE)
                p = r.send('码没' if mode == 'wrong' else '码防')
                self.assertEqual(p['follow_recovery']['term_paint']['applied_count'], 0)
                self.assertIsNone(p['follow_recovery']['term_paint']['failure'])

    def test_reset_failure_and_stop(self):
        r = Reading(self)
        r.send('系统采', '用宜物', '已', '码防')
        p = r.send('止串')
        self.assertEqual(p['reading_progress']['cursor'], 20)
        self.assertFalse(p['reading_progress']['fresh'])
        seek = r.service.seek(r.sid, 0)
        self.assertEqual(seek['reading_progress']['cursor'], 0)
        self.assertIsNone(r.session.term_paint.visible)
        r.send(*INTRO, '系统采')
        with patch('speech.term_paint._prove', side_effect=ValueError):
            p = r.send('用宜物', '已', '码防')
        self.assertEqual(p['follow_recovery']['term_paint']['failure'], 'ValueError')
        self.assertEqual(p['reading_progress'], r.session.follow_bridge.last_reading_progress)
        self.assertNotIn('error', r.service.stop(r.sid))

    def test_earlier_disputed_count_remains_unconfirmed(self):
        rows = ['今天清点库存，', '仓库堆放整齐，', '剩余80箱正在运输', '前往北方工厂，',
                '请按时间领取物资，', '务必登记入库清单。', '取走剩下备品，', '最后记得关门。']
        spoken = ['今天', '清点', '库存', '仓库', '堆放', '整齐', '剩余', '二十', '箱正', '在运输',
                  '前往', '北方', '工厂', '请按', '时间', '领取物资', '务必', '登记', '入库', '清单',
                  '取走', '剩下', '备品', '最后', '记得', '关门']
        r = Reading(self)
        r.service.stop(r.sid)
        rows += PREFIX+['采用一物一码，']+END
        r.sid = r.service.start(rows, alignment_lines=rows[:2]+[rows[2]+rows[3]]+rows[4:],
                                capture={'numericPaintVersion': 1})['id']
        r.session = r.service.sessions[r.sid]
        mask = [dict(line_index=2, start=2, end=4)]
        p = r.send(*spoken)
        self.assertEqual(p['reading_progress']['unconfirmed_numbers'], mask)
        p = r.send(*INTRO, '系统采', '用宜物', '已', '码防')
        self.assertEqual(p['follow_recovery']['term_paint']['applied_count'], 1)
        self.assertEqual(p['reading_progress']['unconfirmed_numbers'], mask)
        self.assertEqual(r.service.stop(r.sid)['reading_progress']['unconfirmed_numbers'], mask)

    def test_independent_switch(self):
        for env in ({'JOYSUN_TERM_PAINT': '0'}, {'JOYSUN_PRESENTATION': '0'}, {}):
            with patch.dict(os.environ, env, clear=True):
                svc = make_service()
                self.addCleanup(svc.close)
                self.assertEqual(svc.status()['termPaintEnabled'], not env)
        r = Reading(self, enabled=False)
        self.assertNotIn('term_paint', r.send('系统采', '用宜物', '已', '码防')['follow_recovery'])
