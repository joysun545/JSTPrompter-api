"""Exercise the normal PCM, recognition-window and export paths with scripted ASR."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from speech.funasr_web_v04310 import FunASRWebService


VOICE = (2000, 2000, 2000)
TAIL = (150, 30, 30)
SILENCE = (0, 0, 0)


class Reread:
    def __init__(self, case, word='秋风吹散浓雾', following='远处钟声响起。', **flags):
        rows = ['山间晚霞如锦，', word+'。', following, '余音久久不散。']
        self.model = Mock()
        self.service = FunASRWebService(model_factory=lambda **kw: self.model, **flags)
        case.addCleanup(self.service.close)
        with patch('speech.funasr_web_v04310.secrets.token_hex', return_value='a' * 32):
            self.sid = self.service.start(rows, alignment_lines=rows)['id']
        self.session = self.service.sessions[self.sid]
        self.frames = []
        self.word = word

    def window(self, text, levels=VOICE, final=''):
        self.model.generate.side_effect = lambda is_final, **kw: [{'text':final if is_final else text}]
        for level in levels:
            pcm = level.to_bytes(2, 'little') * 3200
            self.frames.append(self.service.audio(self.sid, len(self.frames), pcm))
        return self.frames[-1]

    def prime(self, tail=1, prefix_levels=VOICE):
        # Ordinary complete match alone must not authorize a skipped row.
        parts = [self.word[:1], self.word[1:3], self.word[3:-tail]]
        for text in parts + [self.word[-tail:]]:
            self.window(text)
        self.window('', SILENCE)
        self.window('', SILENCE)
        for text in parts[:-1]:
            self.window(text)
        return self.window(parts[-1], prefix_levels)

    def grants(self):
        return [p['seq'] for p in self.frames if p.get('presentation', {}).get('action') == 'grant']

    def core(self):
        fields = ('display_line_index', 'controller', 'reading_cursor', 'reading_progress',
                  'transcript', 'matcher_evidence_chars', 'endpoint', 'final')
        return [tuple(p[k] for k in fields) for p in self.frames]


class CompleteRowTests(unittest.TestCase):
    def test_tail_paints_once_pause_holds_real_reread_resets_and_stop_exports(self):
        with TemporaryDirectory() as temp:
            on = Reread(self, diagnostics_dir=temp)
            off = Reread(self, complete_row_active=False)
            for r in (on, off):
                prefix = r.prime()
                self.assertEqual(prefix['presentation']['action'], 'epoch_reset')
                self.assertTrue(prefix['controller']['resume_guard'])
                self.assertEqual(prefix['controller']['resume_confirmation_count'], 1)
                self.assertEqual(r.grants(), [])
                end = r.window('雾', TAIL)
                self.assertEqual(end['display_line_index'], 0)
                self.assertEqual(end['reading_progress']['line_index'], 2)
                self.assertEqual(end['reading_progress']['raw_char_count'], 0)
                self.assertFalse(end['controller']['trusted_match'])
                self.assertTrue(end['controller']['speech_active'])
                self.assertEqual(end['controller']['resume_confirmation_count'], 2)
                self.assertEqual(r.service.audio(r.sid, end['seq'], (30).to_bytes(2, 'little')*3200), end)
                r.window('', SILENCE)
                paused = r.window('', SILENCE)
                self.assertEqual(sum(p['endpoint'] for p in r.frames[-6:]), 1)
                self.assertEqual(paused['presentation']['visible_index'], end['presentation']['visible_index'])
                r.window('山间')
                back = r.window('晚霞')
                self.assertEqual(back['presentation']['action'], 'epoch_reset')
                self.assertEqual(back['presentation']['visible_index'], 0)
                for part in ('如锦','秋风','吹散浓雾','远处钟','声响起','余音','久久不散'):
                    r.window(part)
                stop = r.service.stop(r.sid)
                self.assertEqual(stop, r.service.stop(r.sid))
                self.assertTrue(stop['final'])
                self.assertEqual(stop['presentation']['action'], 'stopped')
                self.assertEqual(stop['presentation']['visible_index'], 3)
                self.assertEqual(stop['reading_cursor'], 24)
            self.assertEqual(on.core(), off.core())
            self.assertEqual(off.grants(), [])
            self.assertEqual(on.grants(), [29])
            self.assertEqual(on.frames[29]['presentation']['visible_index'], 1)
            self.assertEqual(off.frames[29]['presentation']['visible_index'], 0)
            files = list(Path(temp).iterdir())
            self.assertEqual(len(files), 1)
            record = json.loads(files[0].read_text(encoding='utf-8'))
            self.assertEqual(record['rows'][-1]['event'], 'stop')
            receipt = record['follow_recovery']['complete_row_handoff']
            self.assertEqual(receipt['applied_count'], 1)
            self.assertEqual(receipt['last_application']['proof_id'], on.frames[29]['presentation']['proof_id'])

    def test_other_manuscripts_strong_and_quiet_tails(self):
        for word, n, levels, allowed in (
                ('清泉流过青石桥', 2, VOICE, True), ('春风拂过河岸', 1, TAIL, True),
                ('清泉流过青石桥', 2, TAIL, False), ('春风唤醒五朵花', 1, VOICE, False),
                ('春风拂过河岸', 1, SILENCE, False), ('春风拂过河岸', 1, (30,30,30), False),
                ('春风拂过河岸', 1, (0,0,30), False), ('春风拂过河岸', 1, (150,0,0), False)):
            with self.subTest(word=word, levels=levels):
                r = Reread(self, word)
                r.prime(n)
                last = r.window(word[-n:], levels)
                self.assertEqual(r.grants(), [29] if allowed else [])
                self.assertIsNone(last['follow_recovery']['complete_row_handoff']['failure'])

    def test_ambiguous_incomplete_wrong_repeated_or_stale_never_granted(self):
        for following, levels, texts in (
                ('秋风吹散浓雾。',VOICE,['雾']), ('远处钟声响起。',TAIL,['雾']),
                ('秋风吹散浓雾以后。',VOICE,['雾']),
                ('远处钟声响起。',VOICE,['浓']), ('远处钟声响起。',VOICE,['物']),
                ('远处钟声响起。',VOICE,['雾远']), ('远处钟声响起。',VOICE,['','雾'])):
            with self.subTest(following=following, texts=texts):
                r = Reread(self, following=following)
                r.prime(prefix_levels=levels)
                for text in texts:
                    r.window(text)
                self.assertEqual(r.grants(), [])

    def test_endpoint_seek_stop_and_disabling_parent_invalidate_prefix(self):
        for action in ('endpoint','seek','stop','resume_handoff_active','presentation_active'):
            with self.subTest(action=action):
                flags = {action:False} if action.endswith('_active') else {}
                r = Reread(self, **flags)
                r.prime()
                self.assertEqual(r.service.status()['completeRowHandoffEnabled'], not flags)
                if action == 'endpoint':
                    r.window('', SILENCE)
                    last = r.window('', SILENCE, final='雾')
                    self.assertTrue(last['endpoint'])
                    self.assertEqual(last['asr_delta'], '雾')
                elif action == 'stop':
                    r.model.generate.return_value = [{'text':'雾'}]
                    r.model.generate.side_effect = None
                    stopped = r.service.stop(r.sid)
                    self.assertEqual(stopped['presentation']['visible_index'], 0)
                    self.assertIsNone(r.session.follow_bridge.presentation_projection.prefix)
                else:
                    if action == 'seek':
                        r.service.seek(r.sid, 0)
                    r.window('雾')
                self.assertEqual(r.grants(), [])

    def test_corrupt_source_or_exception_keeps_original_guide(self):
        for fault in ('generation','missing','exception'):
            with self.subTest(fault=fault):
                r = Reread(self)
                r.prime()
                if fault == 'exception':
                    with patch('speech.complete_row_handoff.offer', side_effect=RuntimeError):
                        last = r.window('雾')
                    self.assertEqual(last['follow_recovery']['complete_row_handoff']['failure'],
                                     'complete_row_failed_closed')
                else:
                    if fault == 'generation':
                        r.session.cache_generation += 1
                    else:
                        r.session.matcher._source_event_spans.pop()
                    last = r.window('雾')
                self.assertEqual(r.grants(), [])
                self.assertEqual(last['presentation']['visible_index'], 0)
                self.assertIsNone(last['presentation']['failure'])
                self.assertEqual(last['reading_cursor'], 12)
