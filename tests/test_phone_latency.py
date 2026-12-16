"""No network model or real audio required."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import os
from server import phone_response
from speech.funasr_web_v04310 import FunASRWebService, FunASRError

ROWS = ['精选金句，','规划分镜。','根据内容展开。']
FAST = dict(numericPaintVersion=1, compactRows=True, followRevision=15, requestedWindowMs=480)
class Model:
    def __init__(self, words=()):
        self.calls = []
        self.words = iter(words)

    def generate(self, *, input, cache, chunk_size, is_final, **kwargs):
        self.calls.append((len(input), chunk_size, is_final, cache))
        return [{'text': '' if is_final else next(self.words,'')}]


class TimingTests(unittest.TestCase):
    def prepare(self, words=(), short=True, capture=FAST):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.model = Model(words)
        self.s = FunASRWebService(model_factory=lambda **kwargs:self.model,diagnostics_dir=folder.name)
        self.addCleanup(self.s.close)
        self.s.prepare()
        self.s.short_window = short
        self.meta = self.s.start(ROWS, capture=capture, alignment_lines=ROWS)
        self.sid = self.meta['id']
        self.size = self.meta['maxPacketSamples']
        self.seq = 0
        return self.s.sessions[self.sid]

    def audio(self, sample=1350, size=None):
        pcm = sample.to_bytes(2,'little')*(size or self.size)
        result = self.s.audio(self.sid,self.seq,pcm)
        self.assertEqual(result,self.s.audio(self.sid,self.seq,pcm))
        self.seq += 1
        return result

    def test_fast_and_fallback(self):
        for short in [True,False]:
            session = self.prepare(['精','选京','剧规','划分镜'],short)
            self.assertEqual(self.size,2560 if short else 3200)
            self.assertEqual(self.meta['inferenceWindowMs'],480 if short else 600)
            packets = [self.audio() for i in range(12)]
            self.assertEqual([p['seq'] for p in packets if p['inference_update']],[2,5,8,11])
            self.assertEqual([p['reading_progress']['cursor'] for p in packets[2::3]],[0,2,5,8])
            self.assertEqual(self.model.calls[0][:3],(self.size*3,[0,8,4] if short else [0,10,5],False))
            self.assertEqual(len(self.model.calls),4)
            for p in packets:
                thin=phone_response(p)
                for k in ('presentation','reading_progress','seq','display_line_index','asr_delta'):
                    self.assertEqual(p[k],thin[k])
                self.assertLess(len(json.dumps(thin)),len(json.dumps(p))*.55)
                self.assertNotIn('transcript',thin)
            with self.assertRaises(FunASRError):
                self.s.audio(self.sid,12,bytes(self.size*2+2))
            pause=[self.audio(0) for _ in range(8 if short else 6)]
            self.assertFalse(any(p['endpoint'] for p in pause[:-1]))
            self.assertTrue(pause[-1]['endpoint'])
            self.assertTrue(pause[-1]['controller_evidence_suppressed'])
            self.audio(size=72)
            final=self.s.stop(self.sid)
            doc=json.loads((Path(self.s.diagnostics_dir)/final['diagnostics_file']).read_text())
            self.assertEqual(doc['pipeline'],session.profile)
            self.assertEqual(doc['packet_samples'],self.size)
            self.assertEqual(doc['inference_samples'],3*self.size)
            self.assertEqual(doc['audio_samples'],doc['inferred_samples'])
            self.assertEqual(doc['audio_samples'],(self.seq-1)*self.size+72)
            self.assertIn('精选京剧规划分镜',doc['transcript'])

    def test_isolation_and_seek(self):
        for opts in [{'followRevision':14},{'compactRows':False},{'numericPaintVersion':0},{'requestedWindowMs':600}]:
            self.assertFalse(self.prepare(capture={**FAST,**opts}).fast)
        session=self.prepare()
        self.audio()
        self.s.seek(self.sid,1)
        self.assertEqual(session.discarded_samples,2560)
        self.assertEqual(session.mobile_follow.window_samples,7680)
        for i in range(3): self.audio()
        self.assertEqual(len(self.model.calls),1)
        self.assertEqual(self.model.calls[0][0],7680)

    def test_probe_and_explicit_disable(self):
        self.prepare()
        with patch.dict(os.environ,{'JOYSUN_PHONE_480':'1'}):
            self.assertTrue(self.s._probe_short_window())
            self.assertEqual(len(self.model.calls),5)
            self.assertIsNot(self.model.calls[0][3],self.s.sessions[self.sid].model_cache)
            self.model.generate=lambda **kw: (_ for _ in ()).throw(ValueError('unsupported'))
            self.assertFalse(self.s._probe_short_window())
        with patch.dict(os.environ,{'JOYSUN_PHONE_480':'0'}):
            self.assertFalse(self.s._probe_short_window())

    def test_response_export_live_and_stop_are_distinct(self):
        self.prepare(['精选','金句'], short=False)
        frames = [self.audio() for _ in range(6)]
        for p in frames:
            t = p["timing"]
            self.assertEqual(phone_response(p)["timing"],t)
            self.assertGreaterEqual(t["serviceMs"], t["projectionMs"])
            self.assertGreaterEqual(t["serviceMs"], t["alignmentMs"])
            self.assertEqual(t["alignmentMs"],sum(e["alignment_ms"] for e in p["asr_events"]))
        reply = self.s.stop(self.sid)
        doc = json.loads((Path(self.s.diagnostics_dir)/reply["diagnostics_file"]).read_text())
        for key,value in doc['last_audio_reply'].items():
            self.assertEqual(frames[-1][key],value)
        self.assertEqual(doc["rows"][-2]["timing"],frames[-1]["timing"])
        self.assertEqual(doc["rows"][-1]["event"],"stop")
        self.prepare(capture={**FAST,"followRevision":14})
        self.assertNotIn("timing", self.audio())
