"""No ASR downloads. The deployed venv also exercises the real torch loader."""
import contextlib
import importlib.util
import io
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from speech.funasr_web_v04310 import _cpu_model


class ModelLoading(unittest.TestCase):
    def test_mmap_is_scoped_and_no_unbounded_retry(self):
        config = SimpleNamespace(load=SimpleNamespace(mmap=False))
        calls = []

        @contextlib.contextmanager
        def configure(name, value):
            self.assertEqual(name, "load.mmap")
            self.assertTrue(value)
            config.load.mmap = value
            try:
                yield
            finally:
                config.load.mmap = False

        config.patch = configure

        def rejected(**kwargs):
            calls.append(config.load.mmap)
            raise RuntimeError("bad checkpoint")

        modules = {"funasr": SimpleNamespace(AutoModel=rejected),
                   "torch.utils.serialization": SimpleNamespace(config=config)}
        with patch.dict(sys.modules, modules), self.assertRaisesRegex(RuntimeError, "bad checkpoint"), \
                contextlib.redirect_stdout(io.StringIO()):
            _cpu_model(device="cpu")
        self.assertEqual(calls, [True])
        self.assertFalse(config.load.mmap)

    @unittest.skipUnless(importlib.util.find_spec("torch") and Path("/proc/self/maps").exists(),
                         "Linux release venv with torch required")
    def test_pinned_torch_maps_zip_and_preserves_float_weights(self):
        import torch
        from torch.utils.serialization import config
        previous = config.load.mmap
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve() / "tiny-model.pt"
            weight = torch.arange(4096, dtype=torch.float32).reshape(64, 64)
            torch.save({"weight": weight}, path)

            def build(**kwargs):
                # Match FunASR 1.4.29's actual torch.load call.
                state = torch.load(str(path), map_location="cpu")
                self.assertIn(str(path), Path("/proc/self/maps").read_text())
                module = torch.nn.Linear(64, 64, bias=False)
                module.load_state_dict(state, strict=True)
                return module

            with patch.dict(sys.modules, {"funasr": SimpleNamespace(AutoModel=build)}), \
                    contextlib.redirect_stdout(io.StringIO()):
                model = _cpu_model(device="cpu")
            self.assertEqual(config.load.mmap, previous)
            self.assertTrue(torch.equal(model.weight, weight))
            self.assertEqual(model.weight.dtype, weight.dtype)
            print("PyTorch 文件映射和 FP32 权重一致性检查通过。")
