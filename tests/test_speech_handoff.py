"""V04310 regression tests with synthetic deltas, real matcher and controller."""
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from speech.display_alignment_v0439 import make_display_core as baseline
from speech.display_alignment_v04310 import make_display_core, ResumeRowProjection


class Stream:
    def __init__(self, factory=make_display_core, next_row='微风翻过竹林，',
                 ending='松鼠归巢。', **flags):
        lines = ['露珠缀满了草尖。', '晨光照山谷，', next_row, ending]
        self.m, self.c, self.b = factory(lines, lines, progress_epoch_prefix='fixture:0', **flags)
        self.seq, self.generation = 0, 0
        self.trace = []
        for part in ['露珠', '缀满了', '草尖', '', '', '晨', '光罩山', '谷']:
            self.window(part, silent=not part, endpoint=self.seq == 12)

    def window(self, delta, silent=False, endpoint=False):
        for step in range(3):
            now = (self.seq+1)/5
            event, result = None, None
            if step == 2:
                for kind in (['window','endpoint'] if endpoint else ['window']):
                    native = (0, self.generation, self.seq, kind)
                    before = self.m.continuous_before(delta, 'delta', native) if delta else None
                    match = self.m.add_event(delta, event_id=native) if delta else None
                    event = dict(kind=kind, is_final=kind=='endpoint', event_id=['fixture', *native],
                                 asr_delta=delta, transcript=self.m.raw_transcript,
                                 alignment_transcript=self.m.transcript, capture_time_sec=now)
                    result = self.m.observe_continuous(match, before, event, now=now,
                        endpoint_due=endpoint and kind=='window', silence_seconds=1.2 if endpoint else 0)
                if endpoint:
                    self.generation += 1
                    self.m.endpoint_boundary()
            cue = self.b.update(result, now, 0 if silent else .05, event, endpoint and step == 2)
            self.trace.append((asdict(cue), self.b.reading_cursor, deepcopy(self.b.last_reading_progress),
                               deepcopy(self.b.last_presentation)))
            self.seq += 1

    def finish(self):
        self.b.stop_presentation()
        return self.b.last_presentation


class HandoffTests(unittest.TestCase):
    def test_one_lead_no_second_turn_or_change_to_accepted_core(self):
        old, on, off = Stream(baseline), Stream(), Stream(resume_handoff_active=False)
        for run in (old, on, off):
            self.assertTrue(run.c.diagnostics()['short_row_trust_used'])
            self.assertTrue(run.trace[-1][0]['resume_guard'])
            self.assertEqual(run.trace[-1][-1]['visible_index'], 1)
            for word in ('微风','翻过竹','林松鼠','归巢'):
                run.window(word)
        self.assertEqual(old.trace, off.trace)
        self.assertEqual([item[:3] for item in old.trace], [item[:3] for item in on.trace])
        self.assertEqual([i for i,(a,b) in enumerate(zip(old.trace,on.trace))
                          if a[-1]['visible_index'] != b[-1]['visible_index']], [26,27,28])
        self.assertEqual([row[-1]['action'] for row in on.trace[26:30]],
                         ['grant','hold','hold','base_caught_up'])
        self.assertEqual(on.b.diagnostics()['resume_handoff_v04310']['applied_count'], 1)
        self.assertEqual(old.finish(), on.finish())

    def test_silence_changed_quantity_model_repetition_and_missing_text_refused(self):
        for row, word, ending, silent in (
                ('微风翻过竹林，','微风','松鼠归巢。',True),
                ('微风翻过竹林，','','松鼠归巢。',False),
                ('微风翻过竹林，','微','松鼠归巢。',False),
                ('微风翻过竹林，','晨光','松鼠归巢。',False),
                ('微风翻过竹林，','微风','远山谷微风拂过。',False),
                ('迎一位登山客，','迎1','松鼠归巢。',False),
                ('迎两位登山客，','迎一','松鼠归巢。',False),
                ('看A9型设备，','看A','松鼠归巢。',False)):
            with self.subTest(row=row, word=word, ending=ending, silent=silent):
                old, new = (Stream(factory, row, ending) for factory in (baseline, make_display_core))
                for run in (old,new):
                    run.window(word, silent=silent)
                self.assertEqual(old.trace,new.trace)
                self.assertEqual(new.b.diagnostics()['resume_handoff_v04310']['applied_count'],0)

    def test_interrupted_publish_uses_baseline_and_never_replays_cue(self):
        original_publish = ResumeRowProjection._publish
        def interrupted(instance, bridge, proof):
            original_publish(instance, bridge, proof)
            raise RuntimeError('simulated post-publication failure')
        old, on = Stream(baseline), Stream()
        with patch.object(ResumeRowProjection, '_publish', interrupted):
            for run in (old, on):
                run.window('微风')
                run.window('翻过竹')
        self.assertEqual(old.trace, on.trace)
        state = on.b.diagnostics()['resume_handoff_v04310']
        self.assertEqual(state['applied_count'], 0)
        self.assertIsNone(state['last_application'])
        self.assertEqual(state['failure'], 'handoff_failed_closed')
        self.assertEqual(old.finish(), on.finish())

    def test_stop_before_or_after_handoff_never_turns_or_rewinds(self):
        for early in (True, False):
            run = Stream()
            if not early:
                run.window('微风')
            before = deepcopy(run.b.last_presentation)
            frame = run.finish()
            self.assertEqual(frame['action'], 'stopped')
            self.assertEqual(frame['visible_index'], 1 if early else 2)
            self.assertEqual(frame['visible_index'], before['visible_index'])
            self.assertEqual(frame['cursor'], before['cursor'])
            self.assertIsNone(run.b.presentation_projection.pending_row)


if __name__ == '__main__':
    unittest.main()
