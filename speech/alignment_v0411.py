"""V0.4.1.1 numerical equivalence and continuous committed-evidence bridge.

Raw FunASR text is retained verbatim.  Canonical text is used only for alignment,
and the original P2.6 controller continues to enforce its existing thresholds.
"""
from __future__ import annotations

import re
import unicodedata

from speech.alignment_v041 import WebTextAlignmentV041
from speech_lab.alignment.text_alignment_engine_v21 import normalize


_DIGITS = dict(zip("零〇○一二两三四五六七八九", "0001223456789"))
_SMALL_UNITS = {"十": 10, "百": 100, "千": 1000}
_NUMBER = re.compile(r"[0-9零〇○一二两三四五六七八九十百千万亿]+")


def _number_form(token):
    if not any(char in "十百千万亿" for char in token):
        return "".join(_DIGITS.get(char, char) for char in token)
    total, section, pending = 0, 0, ""
    for char in token:
        if char not in "十百千万亿":
            pending += _DIGITS.get(char, char)
        elif char in _SMALL_UNITS:
            section += (int(pending) if pending else 1) * _SMALL_UNITS[char]
            pending = ""
        elif char == "万":
            section = (section + (int(pending) if pending else 0) or 1) * 10000
            pending = ""
        else:  # 亿 can combine sections, including a preceding 万.
            total = (total + section + (int(pending) if pending else 0) or 1) * 100000000
            section, pending = 0, ""
    return str(total + section + (int(pending) if pending else 0))


def normalize_alignment(text):
    """Canonicalize equivalent written numbers without correcting ASR words.

    Examples: 五百 == 500; 分三次 == 分3次; 三百 != 200.
    Unit-free digit strings keep their leading zeroes for codes/year strings.
    Decimal points between ASCII digits use the same spoken 点 separator.
    """
    value = unicodedata.normalize("NFKC", str(text or "")).lower()
    value = re.sub(r"(?<=[0-9])\.(?=[0-9])", "点", value)
    value = re.sub(r"[-−](?=[0-9零〇○一二两三四五六七八九十百千万亿])", "负", value)
    value = _NUMBER.sub(lambda match: _number_form(match.group()), value)
    return normalize(value)


def _append_raw_overlap(existing, incoming):
    """Merge explicitly overlapping text while preserving its raw spelling."""
    old, new = normalize(existing), normalize(incoming)
    for size in range(min(len(old), len(new)), 0, -1):
        if not old.endswith(new[:size]):
            continue
        for cut in range(1, len(incoming) + 1):
            prefix = normalize(incoming[:cut])
            if prefix == new[:size]:
                return existing + incoming[cut:]
            if len(prefix) > size:
                break
    return existing + incoming


class WebTextAlignmentV0411(WebTextAlignmentV041):
    """The V0.4.1 adapter with numeric canonicalization and explicit evidence."""

    def __init__(self, lines, **kwargs):
        self.raw_lines = [str(line) for line in lines]
        super().__init__([normalize_alignment(line) for line in self.raw_lines], **kwargs)
        self.raw_transcript = ""

    def seek(self, index):
        super().seek(index)
        self.raw_transcript = ""

    def _controller_evidence(self, result):
        # A transport retry, old snapshot or revision-only event cannot supply
        # new controller evidence even if its saved context resembles the script.
        result.controller_evidence_chars = result.evidence_chars if result.advanced else 0
        result.controller_confidence = result.confidence if result.advanced else 0.0
        result.controller_bridge_chars = 0
        result.controller_evidence_source = "row_local" if result.controller_evidence_chars else "none"
        if (not result.advanced or result.evidence_chars <= 0
                or result.candidate_end != result.cursor):
            return result
        maximum = min(result.cursor, len(self.transcript), self.suffix_window)
        matched = 0
        for offset in range(1, maximum + 1):
            if self.transcript[-offset] != self.script[result.cursor - offset]:
                break
            matched += 1
        result.controller_bridge_chars = matched
        if matched > result.controller_evidence_chars:
            result.controller_evidence_chars = matched
            result.controller_confidence = max(result.confidence, min(1.0, matched / 8.0))
            result.controller_evidence_source = "continuous_committed_suffix"
        return result

    def add_event(self, text, mode="delta", event_id=None):
        if mode not in self.MODES:
            raise ValueError("Unknown transcript event mode: " + str(mode))
        if event_id is not None:
            key = (type(event_id), event_id)
            try:
                hash(key)
            except TypeError as exc:
                raise ValueError("Transcript event_id must be hashable") from exc
            if key in self._event_ids:
                result = super().add_event("", mode="snapshot", event_id=event_id)
                result.delta_mode = mode
                self.last_event_mode = mode
                return self._controller_evidence(result)

        incoming = str(text or "")
        if mode == "delta":
            self.raw_transcript += incoming
        elif mode == "overlap":
            self.raw_transcript = _append_raw_overlap(self.raw_transcript, incoming)
        elif mode == "tail_revision":
            self.raw_transcript = incoming
        else:
            old, new = normalize_alignment(self.raw_transcript), normalize_alignment(incoming)
            # Older prefix snapshots cannot replace a newer raw transcript.
            if not (old.startswith(new) and old != new):
                self.raw_transcript = incoming

        canonical = normalize_alignment(incoming if mode == "snapshot" else self.raw_transcript)
        parent_mode = "tail_revision" if mode == "tail_revision" else "snapshot"
        result = super().add_event(canonical, mode=parent_mode, event_id=event_id)
        # Keep the upstream event semantics visible; the parent receives a
        # canonical snapshot so number tokens can span arbitrary audio chunks.
        result.delta_mode = mode
        self.last_event_mode = mode
        return self._controller_evidence(result)

    def add_delta(self, text, event_id=None):
        return self.add_event(text, mode="delta", event_id=event_id)
