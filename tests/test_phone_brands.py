"""Regression tests for phone ASR window splits, native commits and exclusions."""
import unittest
from unittest.mock import Mock

from speech.funasr_web_v04310 import FunASRWebService
from speech.phone_brands import MAX_SPANS
from test_mobile_precision import Stream
from test_numeric_paint import BEGIN, TAIL, REST, VOICE, MASK

ROWS = ['把剪辑交给 AI。', 'JoySun 智能', '一键成片。']
LEAD = ['把剪', '辑交给', 'AI']
PAUSE = [None, None]
FINISH = ['智能一', '键成片']
UNCLEAR = LEAD + PAUSE + ['交', '省智冷', '一键成', '片']


class TestPhoneBrands(unittest.TestCase):
    def play(self, parts, rows=ROWS):
        model = Mock()
        service = FunASRWebService(model_factory=lambda **kw: model)
        self.addCleanup(service.close)
        capture = dict(numericPaintVersion=1, followRevision=13, compactRows=True)
        sid = service.start(rows, capture=capture, alignment_lines=rows)['id']
        frames = []
        for part in parts:
            model.generate.side_effect = lambda is_final, **kw: [{'text': '' if is_final else part or ''}]
            for _ in range(3):
                packet = service.audio(sid, len(frames), VOICE if part is not None else bytes(6400))
                self.assertEqual(packet['presentation']['cursor'], packet['reading_progress']['cursor'])
                frames.append(packet['reading_progress'])
        return frames

    def test_acronym_adjacent_to_name_and_spoken_letters(self):
        for speech in (['AIJoySun'], ['AI', 'JoySun'], ['AI']+list('JoySun'),
                       ['AI']+PAUSE+['J o', 'y S', 'U n'], ['AI']+PAUSE+['Joy', '', 'Sun'],
                       ['AI']+PAUSE+['J', 'OY', '', 'SU', 'n']):
            with self.subTest(speech=speech):
                frames = self.play(LEAD[:-1]+speech+FINISH)
                self.assertEqual(frames[-1]['cursor'], 19)
                self.assertFalse(any(f.get('unconfirmed_spans') for f in frames))

    def test_joined_chinese_suffix_and_weak_ending(self):
        rows = ROWS+['更多内容请','关注我们。']
        for name in (['Joy','Sun智能一键成片'], ['JoySun智能一键成片']):
            frames = self.play(LEAD+PAUSE+name+['更多','内容请','关注','我们'], rows)
            self.assertEqual(frames[-1]['cursor'], 28)
            self.assertNotIn('unconfirmed_spans', frames[-1])
        for rms, hidden in ((.010,False), (.006,True)):
            s = Stream(ROWS[1:])
            s.send('Joy', at=3)
            frame = s.send('Sun', at=6, rms=rms)
            self.assertEqual(bool(frame['reading_progress'].get('unconfirmed_spans')), hidden)
        for gap in (['',''], ['其他']):
            s = Stream(ROWS[1:])
            s.send('Joy', at=3)
            for value in gap:
                s.send(value)
            self.assertEqual(s.send('Sun', at=6)['reading_progress']['unconfirmed_spans'], [[0,6]])

    def test_lexical_one_does_not_change_english_boundary(self):
        for words in (['Joy','Sun智能1','键成片'], ['J','OY','SU','n智能1键','成片']):
            self.assertNotIn('unconfirmed_spans', self.play(LEAD+words)[-1])
        s = Stream(ROWS[1:])
        self.assertEqual(s.send('JoySun1', at=6)['reading_progress']['unconfirmed_spans'], [[0,6]])

    def test_long_split_name(self):
        rows = ['这是开始，', 'ABCDEFGHIJ', 'KLMN 智能', '一键成片。']
        frames = self.play(['这是','开始']+list('ABCDEFGHIJKLMN')+FINISH, rows)
        self.assertEqual(frames[-1]['cursor'], 24)
        self.assertNotIn('unconfirmed_spans', frames[-1])

    def test_separate_evidence_for_each_occurrence(self):
        rows = ['JoySun 智能', '剪辑。', 'JoySun 智能', '一键成片。', '让好内容被', '更好地看见。']
        f = self.play(['JoySun','智能','剪辑','智能','一键成片','让好','内容被','更好','地看见'], rows)
        self.assertEqual(f[-1]['unconfirmed_spans'], [[12,18]])
        for wrong in (['NotJoySun'], ['JoySunset'], ['Joy']+PAUSE+['Sun']):
            self.assertEqual(self.play(LEAD+wrong+FINISH)[-1]['unconfirmed_spans'], [[9,15]])

    def test_voice_ownership_and_no_padding(self):
        for opts in (dict(generation=4), dict(active=False), dict(rms=0),
                     dict(conflict=True), dict(padding=20)):
            s = Stream(ROWS[1:])
            s.send('JoySun', **opts)
            p = s.send('智能一键成片', at=12)
            self.assertEqual(p['reading_progress']['unconfirmed_spans'], [[0,6]])

    def test_only_a_specific_feature_may_recover(self):
        for parts in (['不','是智能','一键成'], ['交','省智冷','二键成'],
                      ['交','省智冷','1键成'], ['交','省智冷','一键']):
            self.assertEqual(self.play(LEAD+PAUSE+parts)[-1]['cursor'], 7)
        rows = ROWS+['ChatGPT 智能','一键成片。']
        self.assertEqual(self.play(UNCLEAR[:-1], rows)[-1]['cursor'], 7)
        preview = self.play(UNCLEAR)[-1]
        self.assertEqual(preview['cursor'], 17)
        self.assertEqual(preview['unconfirmed_spans'], [[9,15]])

    def test_respell_must_be_confirmed_by_the_tracker(self):
        for parts in (list('JoySun'), ['JoySun']):
            frames = self.play(UNCLEAR+PAUSE+parts+FINISH)
            resets = [p for p in frames[1:] if p['reset']]
            self.assertEqual([p['cursor'] for p in resets], [13])
            self.assertNotIn('unconfirmed_spans', frames[-1])
            self.assertEqual(frames[-1]['cursor'], 19)

    def test_literal_next_row_can_rejoin_after_chinese_misrecognition(self):
        rows = ROWS+['每个人都可以','轻松做出','高质量作品。','最后请关注。']
        more = ['每个','人都','可以','轻松','做出','高质量','作品','最后','请关','注']
        result = self.play(UNCLEAR+more, rows)[-1]
        self.assertEqual(result['cursor'], 39)
        self.assertEqual(result['unconfirmed_spans'], [[9,15]])
        self.assertEqual(self.play(UNCLEAR+['每个','客户'], rows)[-1]['cursor'], 17)

    def test_persistent_quantity_exclusion_survives_partial_name(self):
        rows = ['今天清点库存，','仓库堆放整齐，','剩余80箱正在运输','前往北方工厂，',
                '请按时间领取物资，','务必登记入库清单。','取走剩下备品，','最后记得关门。']+ROWS[1:]
        frames = self.play(BEGIN+['剩余','二十']+TAIL+REST+['Joy','Sun']+FINISH, rows)
        for p in frames[-12:]:
            self.assertEqual(p['unconfirmed_numbers'], MASK)
            self.assertNotIn('unconfirmed_spans', p)

    def test_excess_masks_cannot_turn_an_unheard_name_green(self):
        s = Stream(ROWS[1:]*(MAX_SPANS+1))
        for i in range(MAX_SPANS+1):
            p = s.send('交省智能一键成片', at=12*(i+1))
        self.assertEqual(p['reading_progress']['cursor'], MAX_SPANS*12)
        self.assertEqual(len(p['reading_progress']['unconfirmed_spans']), MAX_SPANS)
