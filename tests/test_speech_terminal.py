"""Only an independently sourced final letter may change authorized color.

These are synthetic text events through real preserved alignment/controller
code. Actual PCM/service/transport is covered by the separate native audit.
"""
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from speech.display_alignment_v0438 import make_display_core as frozen_core
from speech.display_alignment_v04310 import make_display_core

CASES = (
    (['清晨我们推开木门，', '窗边微风轻拂树梢。'],
     ['清晨我们', '推开木门', '床边微风', '轻拂树'], '梢'),
    (['傍晚我们收好画笔，', '远处灯光照亮整条街角。'],
     ['傍晚我们', '收好画笔', '远处灯影', '照亮整条街'], '角'),
    (['午后大家回到庭院，', '屋旁泉水缓缓流向石桥。'],
     ['午后大家', '回到庭院', '屋旁全水', '缓缓流向石'], '桥'),
)


def send(core, delta, number, *, kind='window', public=None, mode='delta'):
    matcher, _, bridge = core
    identity = (0, 0, number, kind)
    result = matcher.add_event(delta, mode=mode, event_id=identity) if delta else None
    event = {'kind': kind, 'is_final': kind == 'endpoint',
             'event_id': public if public is not None else ['test', *identity],
             'asr_delta': delta, 'text_mode': mode,
             'transcript': matcher.raw_transcript, 'alignment_transcript': matcher.transcript}
    if kind == 'endpoint':
        matcher.endpoint_boundary()
    cue = bridge.update(result, .6*(number+1), .001 if kind == 'endpoint' else .04,
                        event, endpoint=kind == 'endpoint')
    return result, cue


def prepared(case=CASES[0], factory=make_display_core, **kw):
    lines, parts, _ = case
    core = factory(lines, lines, progress_epoch_prefix='test:0', **kw)
    for number, part in enumerate(parts):
        send(core, part, number)
    return core


class TerminalEvidenceTests(unittest.TestCase):
    def test_three_independent_lower_confidence_suffixes_complete_only_color(self):
        for case in CASES:
            with self.subTest(script=case[0]):
                old, new = prepared(case, frozen_core), prepared(case)
                total = len(new[0].script)
                self.assertEqual(old[2].last_reading_progress['cursor'], total-1)
                self.assertEqual(new[2].last_reading_progress, old[2].last_reading_progress)
                old_result, old_cue = send(old, case[2], 4, kind='endpoint')
                new_result, new_cue = send(new, case[2], 4, kind='endpoint')
                self.assertLess(new_result.confidence, 1)
                self.assertEqual(vars(old_result), vars(new_result))
                self.assertEqual(asdict(old_cue), asdict(new_cue))
                self.assertEqual(old[2].reading_cursor, new[2].reading_cursor)
                self.assertEqual(old[2].last_reading_progress['cursor'], total-1)
                progress = new[2].last_reading_progress
                self.assertEqual(progress['cursor'], total)
                self.assertEqual(progress['raw_char_count'], len(case[0][-1]))
                self.assertTrue(progress['advanced'] and progress['fresh'])
                self.assertEqual(progress['source'], 'committed')
                self.assertEqual(new[2].last_presentation['cursor'], total)
                self.assertEqual(new[2].last_presentation['visible_index'], old[2].last_presentation['visible_index'])
                self.assertEqual(new[2].diagnostics()['terminal_paint_v0439']['applied_count'], 1)

    def test_disabled_fallback_is_identical_to_frozen_color_and_cue(self):
        old, disabled = prepared(factory=frozen_core), prepared(terminal_paint_active=False)
        a, ca = send(old, '梢', 4, kind='endpoint')
        b, cb = send(disabled, '梢', 4, kind='endpoint')
        self.assertEqual(vars(a), vars(b))
        self.assertEqual(asdict(ca), asdict(cb))
        self.assertEqual(old[2].last_reading_progress, disabled[2].last_reading_progress)
        self.assertEqual(disabled[2].diagnostics()['terminal_paint_v0439']['applied_count'], 0)

    def test_original_confidence_one_branch_keeps_priority_including_raw_punctuation(self):
        lines, parts, final = CASES[0]
        case = (lines, parts[:2] + ['窗边微风', '轻拂树'], final)
        for tail in ('梢', '梢。'):
            old, new = prepared(case, frozen_core), prepared(case)
            a, ca = send(old, tail, 4, kind='endpoint')
            b, cb = send(new, tail, 4, kind='endpoint')
            self.assertEqual(vars(a), vars(b))
            self.assertEqual(asdict(ca), asdict(cb))
            self.assertEqual(old[2].last_reading_progress, new[2].last_reading_progress)
            self.assertEqual(new[2].last_reading_progress['cursor'], len(new[0].script))
            self.assertEqual(new[2].diagnostics()['terminal_paint_v0439']['applied_count'], 0)

    def test_wrong_missing_or_decorated_low_confidence_final_never_gets_new_color(self):
        for delta in ('稍', '', '梢。', '（梢）', '梢啊'):
            old, new = prepared(factory=frozen_core), prepared()
            _, ca = send(old, delta, 4, kind='endpoint')
            _, cb = send(new, delta, 4, kind='endpoint')
            self.assertEqual(asdict(ca), asdict(cb))
            self.assertEqual(new[2].last_reading_progress, old[2].last_reading_progress)
            self.assertEqual(new[2].diagnostics()['terminal_paint_v0439']['applied_count'], 0)

    def test_foreign_public_identity_cannot_consume_exact_native_suffix(self):
        for identity in (['other',0,0,4,'endpoint'], ['test',1,0,4,'endpoint'],
                         ['test',0,1,4,'endpoint'], ['test',0,0,99,'endpoint']):
            new = prepared()
            before = deepcopy(new[2].last_reading_progress)
            send(new, '梢', 4, kind='endpoint', public=identity)
            self.assertEqual(new[2].last_reading_progress['cursor'], before['cursor'])
            self.assertEqual(new[2].diagnostics()['terminal_paint_v0439']['applied_count'], 0)

    def test_completion_does_not_mutate_acknowledged_frames_or_replay_on_empty_ticks(self):
        new = prepared()
        acknowledged = new[2].last_reading_progress
        saved = deepcopy(acknowledged)
        _, first_cue = send(new, '梢', 4, kind='endpoint')
        self.assertEqual(acknowledged, saved)
        for number in range(5,9):
            _, cue = send(new, '', number)
            progress = new[2].last_reading_progress
            self.assertEqual(progress['cursor'], len(new[0].script))
            self.assertEqual(progress['source'], 'hold')
            self.assertFalse(progress['advanced'] or progress['fresh'])
            self.assertFalse(cue.switched)
        self.assertEqual(new[2].diagnostics()['terminal_paint_v0439']['applied_count'], 1)


if __name__ == '__main__':
    unittest.main()
