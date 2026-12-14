"""Compatibility and failure checks for streaming session diagnostics."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from speech.funasr_web_v04310 import FunASRWebService


class DiagnosticStorageTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.guest = Path(tmp.name) / "guest"
        model = Mock()
        model.generate.return_value = [{"text": "雨落窗台"}]
        self.service = FunASRWebService(model_factory=lambda **kw: model)
        self.addCleanup(self.service.close)
        lines = ["雨落窗台，", "灯光亮起。"]
        self.sid = self.service.start(lines, alignment_lines=lines, workspace=self.guest,
                                      capture={"label": '麦克风 "A" 🎙\n输入'})["id"]
        self.path = self.guest / "speech_diagnostics" / f"V04310_{self.sid}.json"
        self.service.audio(self.sid, 0, b"\x00\x08" * 3200, workspace=self.guest)

    def stop(self):
        return self.service.stop(self.sid, workspace=self.guest)

    def test_streamed_document_matches_previous_writer_byte_for_byte(self):
        with patch.object(json, "dump", wraps=json.dump) as stream:
            result = self.stop()
        self.assertEqual(result["diagnostics_file"], self.path.name)
        self.assertEqual(stream.call_count, 1)
        document, handle = stream.call_args.args
        self.assertTrue(handle.closed)
        expected = self.guest / "reference.json"
        expected.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        self.assertEqual(self.path.read_bytes(), expected.read_bytes())
        self.assertEqual(document["inference_events"][-1]["asr_delta"], "雨落窗台")
        self.assertEqual(document["rows"][-1]["event"], "stop")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_partial_write_preserves_previous_file_and_finishes_stop(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b"{}")

        def interrupted(document, handle, **kwargs):
            handle.write('{"rows":[')
            handle.flush()
            raise OSError("disk full")

        with patch.object(json, "dump", side_effect=interrupted):
            result = self.stop()
        self.assertTrue(result["final"])
        self.assertEqual(result["transcript"], "雨落窗台")
        self.assertIn("OSError", result["diagnostics_warning"])
        self.assertNotIn("diagnostics_file", result)
        self.assertEqual(self.stop(), result)
        self.assertEqual(self.path.read_bytes(), b"{}")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_replace_failure_removes_temporary_file(self):
        with patch.object(Path, "replace", side_effect=PermissionError):
            result = self.stop()
        self.assertTrue(result["final"])
        self.assertIn("PermissionError", result["diagnostics_warning"])
        self.assertNotIn("diagnostics_file", result)
        self.assertEqual(list(self.path.parent.iterdir()), [])
