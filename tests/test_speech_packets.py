"""Synthetic PCM through the deployed session, aligner and controller.

The network and model weights are deliberately outside this offline test.
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from speech.funasr_web_v04310 import FunASRError, FunASRWebService

ROWS = ["风吹树林，", "雨落窗台。"]
VOICE = b"\x00\x08" * 3200
SILENCE = b"\x00\x00" * 3200


class PacketTests(unittest.TestCase):
    def test_guest_probe_uses_real_framing_without_writing_diagnostics(self):
        from deploy.probe import measure
        model = Mock()
        model.generate.return_value = []
        probe = FunASRWebService(model_factory=lambda **kw: model)
        self.assertEqual(len(measure(probe)), 6)
        self.assertEqual(sum(not call.kwargs["is_final"] for call in model.generate.call_args_list), 6)
        self.assertIsNone(probe.diagnostics_dir)
        self.assertTrue(probe.closed)

    def setUp(self):
        self.model = Mock()
        self.model.generate.side_effect = [[{"text": "风吹树林"}], [], [], [{"text": "雨落"}]]
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.service = FunASRWebService(model_factory=lambda **kw: self.model,
                                        diagnostics_dir=self.temp.name)
        self.addCleanup(self.service.close)
        self.sid = self.service.start(ROWS, alignment_lines=ROWS)["id"]

    def test_packet_windows_pause_stop_and_export(self):
        first = [self.service.audio(self.sid, seq, VOICE) for seq in range(3)]
        self.assertEqual([frame["inference_update"] for frame in first], [False, False, True])
        self.assertEqual(first[-1]["asr_delta"], "风吹树林")
        self.assertEqual(first[-1]["audio_time_sec"], 0.6)
        self.assertEqual(self.model.generate.call_args.kwargs["input"].size, 9600)
        self.assertEqual(self.model.generate.call_args.kwargs["chunk_size"], [0, 10, 5])
        self.assertEqual(self.service.audio(self.sid, 2, VOICE), first[-1])
        self.assertEqual(self.model.generate.call_count, 1)
        for seq, body in ((2, SILENCE), (4, VOICE), (3, VOICE + b"\x00\x00")):
            with self.assertRaises(FunASRError):
                self.service.audio(self.sid, seq, body)
        pause = [self.service.audio(self.sid, seq, SILENCE) for seq in range(3, 9)]
        self.assertEqual([f["endpoint"] for f in pause], [False] * 5 + [True])
        self.assertTrue(pause[-1]["controller_evidence_suppressed"])
        self.assertFalse(pause[-1]["switched"])
        stopped = self.service.stop(self.sid)
        self.assertTrue(stopped["final"])
        self.assertEqual(stopped["presentation"]["action"], "stopped")
        self.assertEqual(stopped["presentation"]["visible_index"],
                         pause[-1]["presentation"]["visible_index"])
        self.assertEqual(self.service.stop(self.sid), stopped)
        self.assertEqual(self.model.generate.call_count, 4)
        filename = stopped["diagnostics_file"]
        self.assertEqual(filename, Path(filename).name)
        exported = json.loads((Path(self.temp.name) / filename).read_text(encoding="utf-8"))
        self.assertEqual(exported["audio_samples"], 9 * 3200)
        self.assertEqual(exported["rows"][-1]["event"], "stop")
        self.assertEqual(exported["inference_events"][-1]["kind"], "endpoint")

    def test_next_start_discards_abandoned_audio_only(self):
        self.service.audio(self.sid, 0, VOICE)
        self.service.sessions[self.sid].last_seen -= 1801
        other = self.service.start(ROWS, alignment_lines=ROWS)["id"]
        self.assertNotIn(self.sid, self.service.sessions)
        self.assertIn(other, self.service.sessions)
        self.assertFalse(list(Path(self.temp.name).iterdir()))
        self.model.generate.assert_not_called()

    def test_model_errors_do_not_reveal_server_paths(self):
        self.model.generate.side_effect = RuntimeError("/private/checkpoint")
        with self.assertRaises(FunASRError) as error:
            for seq in range(3):
                self.service.audio(self.sid, seq, VOICE)
        self.assertNotIn("/private", str(error.exception))
        self.assertNotIn("/private", json.dumps(self.service.stop(self.sid)))
