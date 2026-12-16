"""Server adapter for the V0.4.3.10 streaming and presentation pipeline."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import secrets
import sys
import threading
import time

try:
    import numpy as np
except Exception as exc:
    # NumPy is an ASR dependency, not a prerequisite for camera/recording UI.
    # Binary/ABI import failures must be isolated just like a missing package.
    np = None
    NUMPY_IMPORT_ERROR = type(exc).__name__
else:
    NUMPY_IMPORT_ERROR = None

from speech.alignment_v043 import WebTextAlignmentV043
from speech.alignment_v0411 import normalize_alignment
from speech.display_alignment_v04310 import DisplayLayout, make_display_core
from speech.follow_recovery_v0423 import FollowRecoveryBridge
from speech.lexical_paint import LexicalPaint
from speech.tail_paint import TailPaint
from speech.numeric_paint import NumericPaint
from speech.term_paint import TermPaint
from speech.continuation_paint import ContinuationPaint
from speech.mobile_follow import MobileFollow
from speech.mobile_precision import MobilePrecision
from speech.mobile_continuity import MobileContinuity
from speech.mobile_recovery import MobileRecovery
from speech.mobile_resync import MobileResync
from speech.mobile_bridge import AdjacentMatcher
from speech_lab.alignment.text_alignment_engine_v21 import normalize
from speech.cue_controller_v0423 import ShortEvidenceCueControllerV0423

VERSION = "0.4.3.10"
MODEL = "iic/speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-online"
SAMPLE_RATE = 16000
PACKET_SAMPLES = 3200
INFERENCE_SAMPLES = 9600
CHUNK_SIZE = [0, 10, 5]
ENDPOINT_SILENCE_SECONDS = 1.2
ENDPOINT_SILENCE_SAMPLES = int(SAMPLE_RATE * ENDPOINT_SILENCE_SECONDS)
ENDPOINT_LOW_RMS = 0.007
SPEECH_ON_RMS = 0.012

# torch serialization defaults are process-wide. Only this module loads model
# weights in the service. Test factories do not need torch or the model cache.
_checkpoint_lock = threading.Lock()


def _cpu_model(**params):
    from funasr import AutoModel
    from torch.utils.serialization import config

    # FunASR 1.4.29 calls torch.load(path, map_location=...) without an mmap
    # override. Map the zip-format checkpoint while it copies into the original
    # FP32 module. Do not retry a failed load by allocating a full RAM copy.
    with _checkpoint_lock, config.patch("load.mmap", True):
        if not config.load.mmap:
            raise RuntimeError("PyTorch mmap unavailable")
        print("JSTP model load: mmap enabled", flush=True)
        model = AutoModel(**params)
    print("JSTP model load: ready", flush=True)
    return model


def pipeline_config(fast=False):
    """Shared configuration for inference and authenticated diagnostics."""
    return {"model": MODEL, "device": "cpu", "sample_rate": SAMPLE_RATE,
            "packet_samples": 2560 if fast else PACKET_SAMPLES, "inference_samples": 7680 if fast else INFERENCE_SAMPLES,
            "chunk_size": [0, 8, 4] if fast else list(CHUNK_SIZE), "encoder_chunk_look_back": 4,
            "decoder_chunk_look_back": 1, "batch_size": 1}


def inference_parameters(fast=False):
    config = pipeline_config(fast)
    return {key: config[key] for key in (
        "chunk_size", "encoder_chunk_look_back", "decoder_chunk_look_back", "batch_size")}


def pcm_rms(samples):
    return float(np.sqrt(np.mean((samples.astype(np.float32) / 32768.0) ** 2))) if samples.size else 0.0


class FunASRError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def runtime_info():
    versions = {}
    for package in ("funasr", "numpy", "torch", "modelscope", "kaldi-native-fbank"):
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            versions[package] = None
    return {"python": sys.version.split()[0], "packages": versions}


class Session:
    def __init__(self, lines, start_index, capture=None, alignment_lines=None, *, fast_allowed=False,
                 presentation_active=True, terminal_paint_active=True,
                 resume_handoff_active=True, complete_row_active=True, lexical_paint_active=True, tail_paint_active=True,
                 numeric_paint_active=True, numeric_recovery_active=True, cue_rhythm_active=True,
                 term_paint_active=True, word_guard_active=True, paired_resume_active=True,
                 term_boundary_active=True, partial_tail_active=True,
                 term_cue_active=True, whole_resume_active=True,
                 continuation_active=True):
        if np is None:
            raise FunASRError(503, "NumPy 无法导入，语音跟读暂不可用；拍摄和录像仍可使用。")
        self.presentation_active = bool(presentation_active)
        self.terminal_paint_active = bool(terminal_paint_active)
        self.resume_handoff_active = bool(resume_handoff_active)
        self.complete_row_active = bool(complete_row_active)
        self.lexical_paint_active = bool(lexical_paint_active)
        self.tail_paint_active = bool(tail_paint_active)
        self.numeric_paint_active = bool(numeric_paint_active)
        self.word_guard_active = bool(word_guard_active)
        self.numeric_recovery_active = bool(numeric_recovery_active)
        self.cue_rhythm_active = bool(cue_rhythm_active)
        self.paired_resume_active = bool(paired_resume_active)
        self.term_paint_active = bool(term_paint_active)
        self.term_boundary_active = bool(term_boundary_active)
        self.term_cue_active = bool(term_cue_active)
        self.whole_resume_active = bool(whole_resume_active)
        self.continuation_active = bool(continuation_active)
        self.partial_tail_active = bool(partial_tail_active)
        self.id = secrets.token_hex(16)
        self.lines = list(lines)
        self.alignment_lines = list(alignment_lines) if alignment_lines is not None else None
        self.capture = dict(capture) if capture is not None else None
        self.fast = bool(self.presentation_active and self.alignment_lines is not None and self.capture
                         and self.capture.get("compactRows") is True and self.capture.get("followRevision") == 15
                         and self.capture.get("numericPaintVersion") == 1
                         and self.capture.get("requestedWindowMs") == 480 and fast_allowed)
        self.profile = pipeline_config(self.fast)
        self.lock = threading.RLock()
        self.seq = 0
        self.last_result = None
        self.last_digest = None
        self.closed = False
        self.failed = None
        self.last_seen = time.monotonic()
        self.created_at = self.last_seen
        self.model_cache = {}
        self.pending = np.empty(0, dtype="<i2")
        self.audio_samples = 0
        self.segment_samples = 0
        self.inferred_samples = 0
        self.discarded_samples = 0
        self.inference_calls = 0
        self.flush_padding_samples = 0
        self.seek_count = 0
        self.cache_generation = 0
        self.unfinalized = False
        self.segment_had_speech = False
        self.low_rms_samples = 0
        self.endpoint_count = 0
        self.inference_events = []
        self.rows = []
        self.reset_alignment(start_index)

    def reset_alignment(self, index):
        protocol = (self.capture or {}).get("numericPaintVersion")
        modern = type(protocol) is int and protocol == 1
        self.continuation_paint = ContinuationPaint(
            self.continuation_active and self.presentation_active
            and self.alignment_lines is not None and modern)
        self.term_paint = TermPaint(self.term_paint_active and self.presentation_active
                                    and self.alignment_lines is not None and modern,
                                    extended=self.term_boundary_active)
        self.numeric_paint = NumericPaint(self.numeric_paint_active and self.presentation_active
                                          and self.alignment_lines is not None
                                          and modern,
                                          extended=self.numeric_recovery_active,
                                          word_guard=self.word_guard_active)
        self.tail_paint = TailPaint(self.tail_paint_active and self.presentation_active,
                                    partial=self.partial_tail_active and modern)
        self.lexical_paint = LexicalPaint(self.lexical_paint_active and self.presentation_active)
        if self.alignment_lines is not None:
            use_adjacent = (modern and self.presentation_active and self.capture.get("compactRows") is True
                            and self.capture.get("followRevision") == 16)
            self.matcher, self.controller, self.follow_bridge = make_display_core(
                self.alignment_lines, self.lines, index,
                inner=AdjacentMatcher(self.alignment_lines) if use_adjacent else None,
                progress_epoch_prefix=f"{self.id}:{self.seek_count}",
                presentation_active=self.presentation_active,
                terminal_paint_active=self.terminal_paint_active, resume_handoff_active=self.resume_handoff_active,
                complete_row_active=self.complete_row_active,
                rhythm_active=self.cue_rhythm_active and self.presentation_active and modern,
                paired_resume_active=self.paired_resume_active,
                term_cue_active=self.term_cue_active, whole_resume_active=self.whole_resume_active)
        else:
            # Preserve the existing contract for callers without a display map.
            self.matcher = WebTextAlignmentV043(self.lines)
            self.matcher.seek(index)
            self.controller = ShortEvidenceCueControllerV0423(self.matcher.norm_lines)
            self.controller.display_line = index
            self.controller.last_cursor = self.matcher.cursor
            self.follow_bridge = FollowRecoveryBridge(
                self.lines, self.matcher, self.controller,
                progress_epoch_prefix=f"{self.id}:{self.seek_count}")
        self.mobile_follow = None
        if (modern and self.presentation_active and self.alignment_lines is not None
                and self.capture.get("followRevision") in (12, 13, 14, 15, 16) and self.capture.get("compactRows") is True):
            cls = {12: MobileFollow, 13: MobilePrecision, 14: MobileContinuity, 15: MobileRecovery, 16: MobileResync}[self.capture["followRevision"]]
            self.mobile_follow = cls(self.matcher.layout, index)
            if use_adjacent:
                self.mobile_follow.adjacent = self.matcher.inner
            if isinstance(self.mobile_follow, MobileContinuity):
                self.mobile_follow.ending.enabled = self.terminal_paint_active
            if isinstance(self.mobile_follow, MobilePrecision):
                self.mobile_follow.generation = self.cache_generation
                self.mobile_follow.window_samples = self.profile["inference_samples"]
                self.mobile_follow.window_seconds = self.mobile_follow.window_samples / SAMPLE_RATE
                self.mobile_follow.brands.window_seconds = self.mobile_follow.window_seconds
                self.follow_bridge.window_seconds = self.mobile_follow.window_seconds
                self.follow_bridge.phone_precision = self.mobile_follow
        self.display_line_index = index
        self.preparing_line_index = None
        self.cue_state = "FOLLOW_CURRENT"
        self.last_reason = "awaiting_audio_window"


class FunASRWebService:
    def __init__(self, model_factory=None, diagnostics_dir=None, *, presentation_active=True,
                 terminal_paint_active=True, resume_handoff_active=True, complete_row_active=True,
                 lexical_paint_active=True, tail_paint_active=True,
                 numeric_paint_active=True, numeric_recovery_active=True, cue_rhythm_active=True,
                 term_paint_active=True, word_guard_active=True, paired_resume_active=True,
                 term_boundary_active=True, partial_tail_active=True,
                 term_cue_active=True, whole_resume_active=True,
                 continuation_active=True):
        self.lock = threading.RLock()
        self.inference_lock = threading.RLock()
        # The HTTP handler changes with each packet. Keep native inference
        # and its thread-local scratch space on one long-lived thread.
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jstp-asr")
        self.presentation_active = bool(presentation_active)
        self.terminal_paint_active = bool(terminal_paint_active)
        self.resume_handoff_active = bool(resume_handoff_active)
        self.complete_row_active = bool(complete_row_active)
        self.lexical_paint_active = bool(lexical_paint_active)
        self.tail_paint_active = bool(tail_paint_active)
        self.numeric_paint_active = bool(numeric_paint_active)
        self.word_guard_active = bool(word_guard_active)
        self.numeric_recovery_active = bool(numeric_recovery_active)
        self.cue_rhythm_active = bool(cue_rhythm_active)
        self.paired_resume_active = bool(paired_resume_active)
        self.term_paint_active = bool(term_paint_active)
        self.term_boundary_active = bool(term_boundary_active)
        self.term_cue_active = bool(term_cue_active)
        self.whole_resume_active = bool(whole_resume_active)
        self.continuation_active = bool(continuation_active)
        self.partial_tail_active = bool(partial_tail_active)
        self.model_factory = model_factory
        self.model = None
        self.sessions = {}
        self.completed = OrderedDict()
        self.closed = False
        self.loading = False
        self.short_window = None
        self.load_error = None
        self.diagnostics_dir = Path(diagnostics_dir) if diagnostics_dir is not None else None
        self.runtime = runtime_info()

    def status(self):
        with self.lock:
            try:
                backend_available = np is not None and (self.model_factory is not None or importlib.util.find_spec("funasr") is not None)
            except (ImportError, ValueError):
                backend_available = np is not None and "funasr" in sys.modules
            available = not self.closed and np is not None and (self.model is not None or backend_available)
            ready = not self.closed and not self.loading and np is not None and self.model is not None
            if self.closed:
                message = "FunASR 服务已关闭。"
            elif self.loading:
                message = "FunASR 模型正在首次加载，请稍候。"
            elif np is None:
                message = "NumPy 无法导入，语音跟读暂不可用；拍摄和录像仍可使用。"
            elif self.load_error:
                message = "FunASR 模型加载失败，可重新准备：" + self.load_error
            elif self.model is not None:
                message = "FunASR V0.4.3.10 已加载，可以开始跟读。"
            elif not backend_available:
                message = "当前解释器未找到 FunASR；拍摄和录像仍可使用。"
            else:
                message = "FunASR V0.4.3.10 可用；准备语音后即可跟读。"
            return {"ready": ready, "available": available, "retryable": not self.closed,
                    "can_prepare": not self.closed and not self.loading,
                    "engine": "FunASR Streaming + Text Alignment V2.1 + P2.6",
                    "version": VERSION, "api_version": VERSION, "model": MODEL, "loaded": self.model is not None,
                    "loading": self.loading, "error": self.load_error,
                    "dependency_error": NUMPY_IMPORT_ERROR,
                    "message": message,
                    "sampleRate": SAMPLE_RATE, "packetMs": 200, "inferenceWindowMs": 600,
                    "phoneWindowMs": None if self.short_window is None else (480 if self.short_window else 600),
                    "pipeline": pipeline_config(), "endpointSilenceMs": 1200,
                    "presentationEnabled": self.presentation_active,
                    "terminalPaintEnabled": self.terminal_paint_active,
                    "resumeHandoffEnabled": self.resume_handoff_active,
                    "termBoundaryEnabled": (self.presentation_active and self.term_paint_active
                                            and self.term_boundary_active),
                    "termPaintEnabled": self.presentation_active and self.term_paint_active,
                    "pairedResumeEnabled": (self.presentation_active and self.cue_rhythm_active
                                            and self.paired_resume_active),
                    "cueRhythmEnabled": self.presentation_active and self.cue_rhythm_active,
                    "wordGuardEnabled": (self.presentation_active and self.numeric_paint_active
                                         and self.word_guard_active),
                    "numericRecoveryEnabled": (self.presentation_active and self.numeric_paint_active
                                               and self.numeric_recovery_active),
                    "numericPaintEnabled": self.presentation_active and self.numeric_paint_active,
                    "termCueEnabled": (self.presentation_active and self.term_cue_active
                                        and self.cue_rhythm_active and self.paired_resume_active),
                    "wholeResumeEnabled": (self.presentation_active and self.whole_resume_active
                                           and self.cue_rhythm_active and self.paired_resume_active),
                    "continuationEnabled": self.presentation_active and self.continuation_active,
                    "partialTailEnabled": (self.presentation_active and self.tail_paint_active
                                           and self.partial_tail_active),
                    "tailPaintEnabled": self.presentation_active and self.tail_paint_active,
                    "lexicalPaintEnabled": self.presentation_active and self.lexical_paint_active,
                    "completeRowHandoffEnabled": (self.presentation_active and self.resume_handoff_active
                                                  and self.complete_row_active)}

    def _probe_short_window(self):
        # Run only before publishing a freshly loaded production model. A
        # discarded private cache isolates the synthetic input from all takes.
        if os.environ.get("JOYSUN_PHONE_480", "0") != "1":
            return False
        try:
            cache = {}
            for n in range(5):
                end = n == 4
                start = time.perf_counter()
                result = self._worker.submit(self.model.generate, input=np.zeros(
                    6400 if end else 7680, dtype=np.float32), cache=cache, is_final=end,
                    **inference_parameters(True)).result()
                if (result and (not isinstance(result, list) or not isinstance(result[0], dict)
                               or not isinstance(result[0].get("text", ""), str))):
                    return False
                if 1 <= n <= 3 and time.perf_counter()-start > .32:
                    return False
            return True
        except Exception:
            return False

    def prepare(self):
        """Load once, or raise a retryable 503 while another load is in progress.

        A previous failure is diagnostic history, never a permanent start gate.
        Calling prepare/start again attempts loading again in the same process.
        """
        self._load()
        return self.status()

    def _load(self):
        global np, NUMPY_IMPORT_ERROR
        with self.lock:
            if self.closed:
                raise FunASRError(503, "FunASR 服务已关闭。")
            if np is None:
                try:
                    # A prepare retry may follow an environment repair. Retry
                    # once per explicit request, never loop or install packages.
                    import numpy as recovered_numpy
                except Exception as exc:
                    NUMPY_IMPORT_ERROR = type(exc).__name__
                    self.load_error = "NumPy 无法导入：" + NUMPY_IMPORT_ERROR
                    raise FunASRError(503, "语音依赖暂不可用，可修复后重试；拍摄和录像仍可使用。" + self.load_error) from exc
                np, NUMPY_IMPORT_ERROR = recovered_numpy, None
            if self.model is not None:
                return self.model
            if self.loading:
                raise FunASRError(503, "语音模型正在加载，请稍后重试。")
            self.loading, self.load_error = True, None
        try:
            factory = self.model_factory or _cpu_model
            config = pipeline_config()
            model = self._worker.submit(
                factory, model=config["model"], device=config["device"], disable_update=True,
                ncpu=2, trust_remote_code=False, disable_pbar=True).result()
            with self.lock:
                if self.closed:
                    raise FunASRError(503, "FunASR 服务已关闭。")
                self.model = model
                if self.model_factory is None:
                    self.short_window = self._probe_short_window()
                else:
                    # Synthetic/test factories do not implement arbitrary pre-roll.
                    self.short_window = False
            return model
        except FunASRError:
            raise
        except Exception as exc:
            with self.lock:
                self.load_error = type(exc).__name__
            raise FunASRError(503, "FunASR 模型加载失败，请检查服务器模型和依赖。" + self.load_error) from exc
        finally:
            with self.lock:
                self.loading = False

    @staticmethod
    def _index(index, count):
        if type(index) is not int or not 0 <= index < count:
            raise FunASRError(400, "提词行位置无效。")
        return index

    def _prune_inactive_sessions(self):
        # A closed browser may never deliver stop. No audio finalization or
        # publication of an abandoned session as the latest diagnostics.
        now = time.monotonic()
        with self.lock:
            candidates = list(self.sessions.values())
        for session in candidates:
            with session.lock:
                ttl = 1800 if session.audio_samples else 300
                if now - session.last_seen > ttl:
                    session.closed = True
                    with self.lock:
                        self.sessions.pop(session.id, None)

    def start(self, lines, start_index=0, capture=None, alignment_lines=None, *, workspace=None):
        readable = normalize_alignment if alignment_lines is not None else normalize
        if (not isinstance(lines, list) or not lines or len(lines) > (12000 if alignment_lines is not None else 1000)
                or any(not isinstance(line, str) or not readable(line) for line in lines)):
            raise FunASRError(400, "请提供可朗读的提词行；不能含空行或仅标点的行。")
        if capture is not None and not isinstance(capture, dict):
            raise FunASRError(400, "麦克风采集诊断参数无效。")
        if alignment_lines is not None:
            if (not isinstance(alignment_lines, list) or not alignment_lines or len(alignment_lines) > 1000
                    or any(not isinstance(line, str) or not normalize_alignment(line) for line in alignment_lines)):
                raise FunASRError(400, "识别上下文行无效。")
            try:
                DisplayLayout(alignment_lines, lines)
            except (TypeError, ValueError) as exc:
                raise FunASRError(400, "提词分行与原稿不一致，请重新载入台词。") from exc
        self._index(start_index, len(lines))
        self._prune_inactive_sessions()
        self._load()
        session = Session(lines, start_index, capture=capture, alignment_lines=alignment_lines,
                          fast_allowed=self.short_window is True,
                          presentation_active=self.presentation_active,
                          terminal_paint_active=self.terminal_paint_active, resume_handoff_active=self.resume_handoff_active,
                          complete_row_active=self.complete_row_active,
                          lexical_paint_active=self.lexical_paint_active, tail_paint_active=self.tail_paint_active,
                          numeric_paint_active=self.numeric_paint_active,
                          word_guard_active=self.word_guard_active,
                          numeric_recovery_active=self.numeric_recovery_active,
                          paired_resume_active=self.paired_resume_active,
                          cue_rhythm_active=self.cue_rhythm_active,
                          term_paint_active=self.term_paint_active,
                          term_cue_active=self.term_cue_active,
                          whole_resume_active=self.whole_resume_active,
                          continuation_active=self.continuation_active,
                          partial_tail_active=self.partial_tail_active,
                          term_boundary_active=self.term_boundary_active)
        session.workspace = workspace
        with self.lock:
            if self.closed:
                raise FunASRError(503, "FunASR 服务已关闭。")
            self.sessions[session.id] = session
        return {"id": session.id, "sampleRate": SAMPLE_RATE, "packetMs": session.profile["packet_samples"] // 16,
                "maxPacketSamples": session.profile["packet_samples"],
                "inferenceWindowMs": session.profile["inference_samples"] // 16,
                "startIndex": start_index, "text_mode": "delta", "version": VERSION, "api_version": VERSION,
                "endpointSilenceMs": 1200,
                "engine": "FunASR Streaming + Text Alignment V2.1 + P2.6"}

    def _session(self, sid, workspace):
        with self.lock:
            if self.closed:
                raise FunASRError(503, "FunASR 服务已关闭。")
            session = self.sessions.get(sid)
            if session is None or session.workspace != workspace:
                raise FunASRError(404, "语音会话已结束，请重新开始跟读。")
            return session

    @staticmethod
    def _active(session):
        if session.closed:
            raise FunASRError(410, "语音会话已结束，请重新开始跟读。")
        if session.failed:
            raise FunASRError(503, "本次语音推理已失败，请重新开始跟读。" + session.failed)

    def _generate(self, session, samples, final=False):
        wait_start = time.perf_counter()
        try:
            with self.inference_lock:
                waited = time.perf_counter() - wait_start
                started = time.perf_counter()
                result = self._worker.submit(
                    self.model.generate,
                    input=samples.astype(np.float32) / 32768.0,
                    cache=session.model_cache, is_final=final,
                    **inference_parameters(session.fast)).result()
                duration = time.perf_counter() - started
            if not result:
                text = ""
            elif isinstance(result, list) and isinstance(result[0], dict) and isinstance(result[0].get("text", ""), str):
                text = result[0].get("text", "").strip()
            else:
                raise ValueError("FunASR 返回了不符合约定的文本结果。")
            session.inference_calls += 1
            return text, duration, waited
        except Exception as exc:
            session.failed = type(exc).__name__
            # A failing generate may have partially mutated its cache; never
            # replay its PCM through that cache or acknowledge a previous seq.
            raise FunASRError(503, "FunASR 推理失败，本次跟读已停止，请重新开始。" + session.failed) from exc

    def _payload(self, session, seq, text="", matched=None, cue=None, rms=0.0,
                 inference=False, final=False, infer_seconds=0.0, wait_seconds=0.0,
                 asr_events=None, endpoint=False, endpoint_rationale="not_due",
                 controller_evidence_suppressed=False):
        if cue is not None:
            session.display_line_index = cue.display_line_index
            session.preparing_line_index = cue.preparing_line_index
            session.cue_state = cue.cue_state
            session.last_reason = cue.reason
        cursor = session.matcher.cursor
        line = session.matcher._line_for(cursor)
        length = max(1, session.matcher.ends[line] - session.matcher.starts[line])
        progress = max(0.0, min(1.0, (cursor - session.matcher.starts[line]) / length))
        confidence = matched.confidence if matched is not None else 0.0
        evidence = matched.evidence_chars if matched is not None else 0
        candidate = {
            "line_index": getattr(matched, "candidate_line_index", -1),
            "confidence": getattr(matched, "candidate_confidence", 0.0),
            "evidence_chars": getattr(matched, "candidate_evidence_chars", 0),
            "start": getattr(matched, "candidate_start", -1),
            "end": getattr(matched, "candidate_end", -1),
            "rejection": getattr(matched, "candidate_rejection", ""),
        }
        controller = asdict(cue) if cue is not None else {}
        payload = {"seq": seq, "api_version": VERSION, "text": text, "asr_delta": text, "raw_asr_text": text,
                "transcript": session.matcher.raw_transcript, "alignment_transcript": session.matcher.transcript, "text_mode": "delta", "final": final,
                "display_line_index": session.display_line_index,
                "preparing_line_index": session.preparing_line_index,
                "switched": bool(cue.switched) if cue is not None else False,
                "cue_state": session.cue_state, "reason": session.last_reason,
                "recognition_pos": cursor, "recognition_line_index": line,
                "furthest_recognized_cursor": cursor,
                "reading_cursor": session.follow_bridge.reading_cursor,
                "reading_advanced": session.follow_bridge.last_input_advanced if cue is not None else False,
                "reading_progress": session.follow_bridge.last_reading_progress,
                "follow_recovery": session.follow_bridge.diagnostics(),
                "recognition_progress": progress,
                "matcher_confidence": confidence, "matcher_evidence_chars": evidence,
                "matcher_advanced": bool(matched.advanced) if matched is not None else False,
                "matcher_primary_proposal": getattr(matched, "primary_proposal", None),
                "matcher_prefix_evidence": getattr(matched, "prefix_evidence", None),
                "controller_input_confidence": session.follow_bridge.last_input_confidence if cue is not None and not controller_evidence_suppressed else 0.0,
                "controller_input_evidence_chars": session.follow_bridge.last_input_evidence_chars if cue is not None and not controller_evidence_suppressed else 0,
                "controller_evidence_source": session.follow_bridge.diagnostics().get("evidence_source", "none") if cue is not None else "none",
                "controller_bridge_chars": getattr(matched, "controller_bridge_chars", 0) if matched is not None else 0,
                "matcher_reason": matched.reason if matched is not None else (
                    "no_asr_text" if inference else "audio_buffering"),
                "matcher_candidate_line": candidate["line_index"],
                "candidate_confidence": candidate["confidence"],
                "candidate_evidence_chars": candidate["evidence_chars"],
                "candidate": candidate,
                "committed": {"cursor": cursor, "confidence": confidence, "evidence_chars": evidence},
                "controller": controller, "controller_tick": cue is not None,
                "fresh_match": controller.get("fresh_match", False),
                "trusted_match": controller.get("trusted_match", False),
                "effective_confidence": controller.get("effective_confidence", 0.0),
                "effective_evidence_chars": controller.get("effective_evidence_chars", 0),
                "audio_rms": round(rms, 6), "inference_update": inference,
                "window_rms": (asr_events[-1]["window_rms"] if asr_events else None),
                "asr_events": list(asr_events or []), "endpoint": endpoint,
                "endpoint_count": session.endpoint_count,
                "endpoint_rationale": endpoint_rationale,
                "endpoint_low_rms_seconds": session.low_rms_samples / SAMPLE_RATE,
                "unfinalized_cache": session.unfinalized,
                "controller_evidence_suppressed": controller_evidence_suppressed,
                "audio_samples": session.audio_samples,
                "audio_time_sec": session.audio_samples / SAMPLE_RATE,
                "capture_time_sec": session.audio_samples / SAMPLE_RATE,
                "server_elapsed_sec": round(time.monotonic() - session.created_at, 6),
                "pending_samples": int(session.pending.size),
                "inferred_samples": session.inferred_samples,
                "discarded_samples": session.discarded_samples,
                "inference_seconds": round(infer_seconds, 6),
                "inference_ms": round(infer_seconds * 1000.0, 3),
                "inference_wait_seconds": round(wait_seconds, 6)}
        presentation = getattr(session.follow_bridge, "last_presentation", None)
        if presentation is not None:
            wire = deepcopy(presentation)
            # Packet identity belongs to this accepted service request; never
            # mutate the bridge's published snapshot or an older response.
            wire.update(seq=seq, session_id=session.id, seek_count=session.seek_count)
            payload["presentation"] = wire
            session.lexical_paint.publish(payload, session.matcher, matched, SPEECH_ON_RMS)
            session.tail_paint.publish(payload, session.matcher, matched, SPEECH_ON_RMS)
            session.numeric_paint.publish(payload, session.matcher, matched, SPEECH_ON_RMS)
            session.term_paint.publish(payload, session.matcher, matched, SPEECH_ON_RMS)
            session.continuation_paint.publish(payload, session.matcher, matched, SPEECH_ON_RMS)
            if session.mobile_follow is not None:
                session.mobile_follow.publish(payload, matched)
        return payload

    @staticmethod
    def _record(session, payload, event="audio"):
        row = {key: payload[key] for key in (
            "seq", "audio_samples", "audio_time_sec", "pending_samples", "inferred_samples",
            "furthest_recognized_cursor", "reading_cursor", "reading_advanced", "reading_progress", "follow_recovery",
            "discarded_samples", "audio_rms", "inference_update", "inference_seconds",
            "inference_wait_seconds", "recognition_pos", "recognition_line_index",
            "recognition_progress", "matcher_confidence", "matcher_evidence_chars", "matcher_primary_proposal", "matcher_prefix_evidence",
            "matcher_advanced", "matcher_reason", "candidate", "committed", "controller",
            "controller_input_confidence", "controller_input_evidence_chars", "controller_evidence_source", "controller_bridge_chars",
            "display_line_index", "cue_state", "reason", "final")}
        row.update({key: payload[key] for key in (
            "window_rms", "asr_events", "endpoint", "endpoint_count", "endpoint_rationale",
            "endpoint_low_rms_seconds", "unfinalized_cache", "controller_evidence_suppressed",
            "capture_time_sec", "server_elapsed_sec", "inference_ms")})
        if "presentation" in payload:
            row["presentation"] = deepcopy(payload["presentation"])
        if "timing" in payload:
            row["timing"] = payload["timing"].copy()
        row["event"] = event
        if payload["inference_update"]:
            row.update(asr_delta=payload["asr_delta"], transcript=payload["transcript"], alignment_transcript=payload["alignment_transcript"])
        session.rows.append(row)

    def _infer_event(self, session, samples, seq, kind, final=False, captured_samples=None):
        """Run one ordered shared-model call and retain its raw delta identity."""
        captured_samples = int(samples.size) if captured_samples is None else captured_samples
        text, duration, waited = self._generate(session, samples, final=final)
        align_start = time.perf_counter()
        session.inferred_samples += captured_samples
        session.unfinalized = not final
        native_id = (session.seek_count, session.cache_generation, seq, kind)
        level = round(pcm_rms(samples), 6)
        if isinstance(session.mobile_follow, MobileResync):
            session.matcher.inner.note_window(native_id, text, level,
                kind == "window" and not final and captured_samples == samples.size == session.profile["inference_samples"])
        before_hook = getattr(session.matcher, "continuous_before", None)
        before = before_hook(text, "delta", native_id) if before_hook is not None and text else None
        matched = (session.matcher.add_event(text, mode="delta", event_id=native_id)
                   if text else None)
        event = {"kind": kind, "is_final": final,
                 "event_id": [session.id, session.seek_count, session.cache_generation, seq, kind], "input_samples": int(samples.size),
                 "captured_samples": captured_samples,
                 "padding_samples": int(samples.size) - captured_samples,
                 "capture_time_sec": session.audio_samples / SAMPLE_RATE,
                 "audio_end_sample": session.inferred_samples + session.discarded_samples,
                 "window_rms": level, "asr_delta": text,
                 "transcript": session.matcher.raw_transcript,
                 "alignment_transcript": session.matcher.transcript,
                 "matcher_evidence_chars": matched.evidence_chars if matched is not None else 0,
                 "controller_evidence_chars": getattr(matched, "controller_evidence_chars", 0),
                 "matcher_prefix_evidence": getattr(matched, "prefix_evidence", None),
                 "inference_seconds": round(duration, 6), "inference_ms": round(duration * 1000, 3),
                 "inference_wait_seconds": round(waited, 6)}
        observe_hook = getattr(session.matcher, "observe_continuous", None)
        if observe_hook is not None:
            endpoint_due = bool(session.unfinalized and session.segment_had_speech
                                and session.low_rms_samples >= ENDPOINT_SILENCE_SAMPLES)
            matched = observe_hook(matched, before, event,
                                   now=session.audio_samples / SAMPLE_RATE,
                                   endpoint_due=endpoint_due,
                                   silence_seconds=session.low_rms_samples / SAMPLE_RATE)
            event["matcher_evidence_chars"] = matched.evidence_chars if matched is not None else 0
            event["controller_evidence_chars"] = getattr(matched, "controller_evidence_chars", 0)
            event["matcher_prefix_evidence"] = getattr(matched, "prefix_evidence", None)
            event["continuous_evidence"] = session.matcher.continuous_diagnostics()
        if isinstance(session.mobile_follow, MobileRecovery):
            event["alignment_ms"] = round((time.perf_counter()-align_start)*1000, 3)
        session.inference_events.append(event)
        return matched, event, duration, waited

    def _finalize_stream(self, session, seq, kind):
        """Flush every unseen real sample exactly once, then replace only ASR cache."""
        tail = session.pending
        real_samples = int(tail.size)
        if not real_samples:
            tail = np.zeros(6400 if session.fast else SAMPLE_RATE // 2, dtype="<i2")
            session.flush_padding_samples += int(tail.size)
        result = self._infer_event(session, tail, seq, kind, final=True, captured_samples=real_samples)
        session.pending = np.empty(0, dtype="<i2")
        session.model_cache = {}
        session.cache_generation += 1
        session.segment_samples = 0
        session.segment_had_speech = False
        return result

    def audio(self, sid, seq, body, *, workspace=None):
        if (type(seq) is not int or seq < 0 or not isinstance(body, (bytes, bytearray))
                or not body or len(body) % 2 or len(body) > PACKET_SAMPLES * 2):
            raise FunASRError(400, "需要最多200ms的16kHz单声道PCM16音频包。")
        session = self._session(sid, workspace)
        if len(body) > session.profile["packet_samples"] * 2:
            raise FunASRError(400, "音频包超过协商的采样数。")
        digest = hashlib.sha256(body).digest()
        with session.lock:
            self._active(session)
            session.last_seen = time.monotonic()
            if seq == session.seq - 1:
                if (session.last_result is not None and session.last_result["seq"] == seq
                        and digest == session.last_digest):
                    return session.last_result
                raise FunASRError(409, "重复音频包与已确认的内容不一致。")
            if seq != session.seq:
                raise FunASRError(409, "音频包序号不连续，请重新开始跟读。")
            audio_start = time.perf_counter()
            pcm = np.frombuffer(body, dtype="<i2").copy()
            session.audio_samples += pcm.size
            session.segment_samples += pcm.size
            rms = pcm_rms(pcm)
            session.low_rms_samples = session.low_rms_samples + int(pcm.size) if rms <= ENDPOINT_LOW_RMS else 0
            if rms >= SPEECH_ON_RMS:
                session.segment_had_speech = True
            session.pending = np.concatenate((session.pending, pcm))
            matched, duration, waited = None, 0.0, 0.0
            events = []
            stride = session.profile["inference_samples"]
            if session.pending.size >= stride:
                window = session.pending[:stride]
                matched, event, duration, waited = self._infer_event(session, window, seq, "window")
                session.pending = session.pending[stride:].copy()
                events.append(event)
            endpoint = bool(session.unfinalized and session.segment_had_speech
                            and session.low_rms_samples >= ENDPOINT_SILENCE_SAMPLES)
            if endpoint:
                final_match, event, seconds, wait = self._finalize_stream(session, seq, "endpoint")
                duration += seconds
                waited += wait
                matched = final_match if final_match is not None else matched
                events.append(event)
                session.endpoint_count += 1
                session.matcher.endpoint_boundary()
                rationale = "sustained_captured_silence_1200ms_after_speech"
            elif not session.unfinalized:
                rationale = "no_unfinalized_inference"
            elif not session.segment_had_speech:
                rationale = "no_speech_since_last_final"
            else:
                rationale = "waiting_for_1200ms_captured_silence"
            text = "".join(event["asr_delta"] for event in events)
            # Ticks use captured PCM time, independent of HTTP/inference delay.
            # Buffering ticks supply exactly zero fresh matching evidence.
            # Late endpoint text is visible and aligned, but cannot authorize a
            # pause-time page turn or count as post-resume re-acquisition.
            projection_start = time.perf_counter()
            cue = session.follow_bridge.update(
                matched, now=session.audio_samples / SAMPLE_RATE, rms=rms,
                inference_event=events[-1] if events else None, endpoint=endpoint)
            if events:
                events[-1]["follow_input"] = {
                    "reading_cursor": session.follow_bridge.reading_cursor,
                    "advanced": session.follow_bridge.last_input_advanced,
                    "confidence": session.follow_bridge.last_input_confidence,
                    "evidence_chars": session.follow_bridge.last_input_evidence_chars,
                    "display_line_index": cue.display_line_index,
                    "reading_progress": session.follow_bridge.last_reading_progress,
                    "audio_rms": rms,
                    "controller": asdict(cue),
                    "cue_policy": session.controller.diagnostics()}
            payload = self._payload(session, seq, text, matched, cue, rms, bool(events),
                                    infer_seconds=duration, wait_seconds=waited, asr_events=events,
                                    endpoint=endpoint, endpoint_rationale=rationale,
                                    controller_evidence_suppressed=endpoint)
            if events and "presentation" in payload:
                events[-1]["presentation"] = deepcopy(payload["presentation"])
                report = payload["follow_recovery"]
                mobile = report.get("m16") or report.get("m15") or report.get("m14") or report.get("m13") or report.get("m12")
                if mobile:
                    events[-1]["mobile_follow"] = {**mobile,
                        "progress": deepcopy(payload["reading_progress"])}
            session.seq += 1
            if isinstance(session.mobile_follow, MobileRecovery):
                done = time.perf_counter()
                payload["timing"] = {
                    "serviceMs": round((done-audio_start)*1000, 3),
                    "alignmentMs": round(sum(e["alignment_ms"] for e in events), 3),
                    "projectionMs": round((done-projection_start)*1000, 3)}
            session.last_digest, session.last_result = digest, payload
            self._record(session, payload)
            return payload

    def seek(self, sid, line_index, *, workspace=None):
        session = self._session(sid, workspace)
        self._index(line_index, len(session.lines))
        with session.lock:
            self._active(session)
            session.last_seen = time.monotonic()
            # Seeking is an explicit recognition boundary. Discard old unseen
            # PCM and replace the cache, rather than emitting stale old-position
            # words into the new matcher's transcript. Sequence/time stay intact.
            discarded = int(session.pending.size)
            session.discarded_samples += discarded
            session.pending = np.empty(0, dtype="<i2")
            session.model_cache = {}
            session.segment_samples = 0
            session.unfinalized = False
            session.segment_had_speech = False
            session.low_rms_samples = 0
            session.cache_generation += 1
            session.seek_count += 1
            session.reset_alignment(line_index)
            session.last_reason = "manual_seek_cache_reset"
            payload = self._payload(session, session.seq - 1)
            payload.update(startIndex=line_index, seeked=True, discarded_on_seek=discarded)
            self._record(session, payload, event="seek")
            return payload

    def _save_diagnostics(self, session, payload):
        directory = session.workspace / "speech_diagnostics" if session.workspace else self.diagnostics_dir
        if directory is None:
            return
        try:
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"V04310_{session.id}.json"
            document = {"version": VERSION, "api_version": VERSION, "runtime": self.runtime, "model": MODEL,
                        "sample_rate": SAMPLE_RATE, "packet_samples": session.profile["packet_samples"],
                        "inference_samples": session.profile["inference_samples"], "chunk_size": session.profile["chunk_size"],
                        "encoder_chunk_look_back": 4, "decoder_chunk_look_back": 1,
                        "text_mode": "delta", "lines": session.lines,
                        "alignment_lines": session.alignment_lines,
                        "coordinate_space": "display_rows_v1" if session.alignment_lines is not None else "legacy_lines",
                        "capture": session.capture,
                        "audio_samples": session.audio_samples,
                        "inferred_samples": session.inferred_samples,
                        "discarded_samples": session.discarded_samples,
                        "flush_padding_samples": session.flush_padding_samples,
                        "failed": session.failed, "transcript": session.matcher.raw_transcript,
                        "alignment_transcript": session.matcher.transcript,
                        "normalization": "numeric_value_v1",
                        "follow_recovery": payload["follow_recovery"],
                        "pipeline": session.profile,
                        "endpoint_silence_seconds": ENDPOINT_SILENCE_SECONDS,
                        "endpoint_count": session.endpoint_count,
                        "inference_events": session.inference_events,
                        "rows": session.rows}
            if isinstance(session.mobile_follow, MobileRecovery) and session.last_result:
                # Stop flush is diagnostic only. It may have different reading
                # progress from the final audio reply (itself not proof of paint).
                document["last_audio_reply"] = {k:session.last_result.get(k) for k in
                    ("seq","capture_time_sec","reading_progress","display_line_index","timing")}
            tmp = path.with_suffix(".tmp")
            try:
                # Keep the existing UTF-8 format without building a second
                # in-memory copy of the whole session during stop.
                with tmp.open("w", encoding="utf-8") as out:
                    json.dump(document, out, ensure_ascii=False, indent=2)
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)
            payload["diagnostics_file"] = path.name
        except Exception as exc:
            payload["diagnostics_warning"] = f"语音诊断保存失败：{type(exc).__name__}"

    def stop(self, sid, *, workspace=None):
        cache_key = (workspace, sid)
        with self.lock:
            if cache_key in self.completed:
                return self.completed[cache_key]
            session = self.sessions.get(sid)
        if (session is None and workspace is not None) or (session and session.workspace != workspace):
            raise FunASRError(404, "此工作台没有这个语音会话。")
        if session is None:
            return {"text": "", "asr_delta": "", "final": True, "text_mode": "delta"}
        with session.lock:
            if session.closed:
                with self.lock:
                    return self.completed.get(cache_key, {"text": "", "final": True})
            session.closed = True
            stop_presentation = getattr(session.follow_bridge, "stop_presentation", None)
            if stop_presentation is not None:
                try:
                    stop_presentation()
                except Exception:
                    # No optional presentation failure can block the accepted
                    # ASR tail flush, session close or recording independence.
                    try:
                        session.follow_bridge._disable_presentation("stop_notification_failed")
                    except Exception:
                        pass
            text, matched, duration, waited = "", None, 0.0, 0.0
            events = []
            if (session.pending.size or session.unfinalized) and not session.failed:
                try:
                    matched, event, duration, waited = self._finalize_stream(session, session.seq, "stop")
                    events.append(event)
                    text = event["asr_delta"]
                except FunASRError:
                    pass  # Release recording resources even if finalization fails.
            if session.failed:
                session.discarded_samples += int(session.pending.size)
            session.pending = np.empty(0, dtype="<i2")
            session.model_cache = {}
            # A stop flush may reveal a last word but never turns another page.
            payload = self._payload(session, session.seq - 1, text, matched,
                                    inference=bool(events), final=True,
                                    infer_seconds=duration, wait_seconds=waited, asr_events=events,
                                    endpoint_rationale="explicit_stop",
                                    controller_evidence_suppressed=True)
            if session.failed:
                payload["error"] = session.failed
                payload["reason"] = "inference_failed"
            self._record(session, payload, event="stop")
            self._save_diagnostics(session, payload)
            with self.lock:
                self.sessions.pop(sid, None)
                self.completed[cache_key] = payload
                while len(self.completed) > 64:
                    self.completed.popitem(last=False)
            return payload

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            sessions = list(self.sessions.values())
        # stop serializes finalization with in-flight audio and all other model
        # calls. New requests cannot acquire/create sessions after closed=True.
        try:
            for session in sessions:
                self.stop(session.id, workspace=session.workspace)
        finally:
            self._worker.shutdown(wait=True)
