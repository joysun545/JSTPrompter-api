"""A spoken-text paint cursor, independent of page-turn authorization.

Only accepted, newly committed positions can paint a fuzzy alignment.  An
exact current-row prefix may paint early without changing any matcher/controller
position.  Numeric tokens are painted atomically in the original script.
"""
from __future__ import annotations

import bisect
import json
import re
import unicodedata

from speech.alignment_v0411 import normalize_alignment


_NUMERALS = "0-9零〇○一二两三四五六七八九十百千万亿"
_NUMERIC_TOKEN = re.compile(
    rf"[-−负]?[{_NUMERALS}]+(?:,[0-9]{{3}})*(?:[.点][{_NUMERALS}]+)?"
)


def _raw_units(text):
    """Original code-point spans with NFKC expansion and combining marks."""
    units = []
    for offset, char in enumerate(text):
        if units and unicodedata.combining(char):
            start, _, _ = units[-1]
            units[-1] = (start, offset + 1,
                         unicodedata.normalize("NFKC", text[start:offset + 1]).lower())
        else:
            units.append((offset, offset + 1, unicodedata.normalize("NFKC", char).lower()))
    return units


class _LineMap:
    def __init__(self, text):
        self.raw = str(text)
        self.canonical = normalize_alignment(self.raw)
        units = _raw_units(self.raw)
        folded = "".join(value for _, _, value in units)
        owners = [index for index, (_, _, value) in enumerate(units) for _ in value]
        numeric_ranges = []
        for token in _NUMERIC_TOKEN.finditer(folded):
            if token.start() < token.end():
                numeric_ranges.append((owners[token.start()], owners[token.end() - 1] + 1))
        by_start = {start: end for start, end in numeric_ranges}
        self.groups = []
        cursor, index = 0, 0
        while index < len(units):
            stop = max(index + 1, by_start.get(index, index + 1))
            start_raw, end_raw = units[index][0], units[stop - 1][1]
            value = normalize_alignment(self.raw[start_raw:end_raw])
            self.groups.append((cursor, cursor + len(value), start_raw, end_raw, value))
            cursor += len(value)
            index = stop
        # Rare cross-character compatibility compositions are kept atomic,
        # rather than inventing an incorrect normalized/raw character offset.
        if "".join(group[4] for group in self.groups) != self.canonical:
            self.groups = [(0, len(self.canonical), 0, len(self.raw), self.canonical)]

    def raw_count(self, count):
        count = max(0, min(int(count), len(self.canonical)))
        painted = 0
        for start, end, raw_start, raw_end, value in self.groups:
            if value:
                if end > count:
                    break
                painted = raw_end
            elif painted and start <= count:
                painted = raw_end  # punctuation belongs to the preceding read glyph
        return painted

    def atomic_frontier(self, count):
        """Do not publish a UI-only prefix inside a number/NFKC expansion."""
        result = 0
        for start, end, _, _, value in self.groups:
            if value and end <= count:
                result = end
            elif value and end > count:
                break
        return result


def _event_identity(event):
    identity = event.get("event_id")
    if identity is None and "seq" in event:
        identity = (event.get("session_id"), event["seq"], event.get("kind"))
    if identity is None:
        return None
    return json.dumps(identity, ensure_ascii=False, sort_keys=True, default=str)


class ReadingProgressTracker:
    def __init__(self, lines):
        self.maps = [_LineMap(str(line)) for line in lines]
        self.starts, offset = [], 0
        for line in self.maps:
            self.starts.append(offset)
            offset += len(line.canonical)
        self.total_chars = offset
        self.cursor = None
        self.committed_cursor = None
        self.epoch = None
        self._seen_events = set()
        self._seen_epochs = set()
        self._last_raw = ""
        self._segment_raw = ""
        self._prefix_row = None
        self._last_basis = None

    def _row_for(self, cursor):
        if not self.maps:
            return 0
        return max(0, min(len(self.maps) - 1, bisect.bisect_right(self.starts, cursor) - 1))

    def _frame(self, *, advanced=False, fresh=False, reset=False, source="hold"):
        cursor = int(self.cursor or 0)
        row = self._row_for(cursor)
        line = self.maps[row] if self.maps else _LineMap("")
        local = cursor - self.starts[row] if self.starts else 0
        return {"epoch": str(self.epoch or ""), "cursor": cursor,
                "line_index": row, "raw_char_count": line.raw_count(local),
                "raw_line_length": len(line.raw), "advanced": bool(advanced),
                "fresh": bool(fresh), "reset": bool(reset), "source": source}

    def update(self, matcher, matched, reading_cursor, inference_event=None, *,
               accepted_advanced=False, confidence=0, evidence_chars=0,
               epoch="", endpoint=False, rebase=False):
        """Return a paint-only frame without mutating ``matcher`` or ``matched``.

        The caller passes its chosen global/local reading matcher.  It must
        change ``epoch`` on seek/reacquisition; event identities remain unique
        across the session.  Missing/duplicate/final/revision events never
        consume a saved matched object as fresh evidence.
        """
        value = max(0, min(int(reading_cursor), self.total_chars))
        epoch = str(epoch)
        prior = self.cursor
        changed_epoch = self.epoch != epoch
        if changed_epoch and epoch in self._seen_epochs:
            return self._frame()
        reset = changed_epoch
        if reset or self.cursor is None:
            row = self._row_for(value)
            baseline = self.starts[row] if self.starts else 0
            # Explicit seek positions are row starts.  A diagnostic position
            # inside an unverified row cannot initialize already-read glyphs.
            self.cursor = self.committed_cursor = baseline
            self.epoch = epoch
            self._seen_epochs.add(epoch)
            self._segment_raw = ""
            self._last_raw = ""
            self._prefix_row = row
            self._last_basis = id(matcher)
        event = inference_event if isinstance(inference_event, dict) else {}
        identity = _event_identity(event)
        raw = str(getattr(matcher, "raw_transcript", ""))
        mode = event.get("text_mode", getattr(matched, "delta_mode", "delta"))
        duplicate = identity is not None and identity in self._seen_events
        if identity is not None:
            self._seen_events.add(identity)
        final = bool(endpoint or event.get("is_final") or event.get("kind") in ("endpoint", "stop"))
        if final:
            self._last_raw = raw
            self._segment_raw = ""
            self._prefix_row = self._row_for(self.cursor)
            return self._frame(reset=reset)
        revised = bool(mode == "tail_revision" or (self._last_raw and not raw.startswith(self._last_raw)))
        if revised:
            self._last_raw, self._segment_raw = raw, ""
            self._prefix_row = self._row_for(self.cursor)
            return self._frame(reset=reset)
        if (not event or identity is None or duplicate
                or mode not in ("delta", "snapshot", "overlap")
                or not normalize_alignment(event.get("asr_delta", event.get("text", "")))):
            return self._frame(reset=reset)

        # Canonicalization may replace a split numeric token.  The authoritative
        # matcher owns its protocol; zero fresh canonical characters never
        # count as another paint event (including repeated cumulative snapshots).
        if int(getattr(matcher, "last_event_fresh_chars", 0)) <= 0:
            self._last_raw = raw
            return self._frame(reset=reset)
        basis_changed = self._last_basis != id(matcher)
        if basis_changed:
            self._segment_raw = ""
            self._last_raw = raw
            self._last_basis = id(matcher)
        else:
            new_raw = raw[len(self._last_raw):] if raw.startswith(self._last_raw) else ""
            self._segment_raw += new_raw
            self._last_raw = raw

        accepted = bool(accepted_advanced and matched is not None and matched.advanced
                        and matched.cursor == value and matched.candidate_end == value
                        and float(confidence or 0) > 0 and int(evidence_chars or 0) > 0
                        and not getattr(matched, "numeric_conflicts", []))
        if accepted and (reset or value > self.committed_cursor):
            before_row = self._row_for(self.cursor)
            self.committed_cursor = value
            self.cursor = value if reset else max(self.cursor, value)
            after_row = self._row_for(self.cursor)
            if after_row != before_row:
                self._segment_raw = ""
                self._prefix_row = after_row
            return self._frame(advanced=prior != self.cursor, fresh=True, reset=reset, source="committed")

        # A tiny exact current-row prefix provides immediate visible feedback
        # while the matcher still waits for enough evidence to commit a page.
        row = self._row_for(self.committed_cursor)
        if (self.maps and self.committed_cursor == self.starts[row]
                and self._prefix_row == row and self._segment_raw):
            prefix = normalize_alignment(self._segment_raw)
            target = self.maps[row].canonical
            if len(prefix) >= 2 and target.startswith(prefix):
                safe = self.maps[row].atomic_frontier(len(prefix))
                candidate = self.starts[row] + safe
                if safe >= 2 and candidate > self.cursor:
                    self.cursor = candidate
                    return self._frame(advanced=True, fresh=True, reset=reset, source="exact_prefix")
        return self._frame(reset=reset)
