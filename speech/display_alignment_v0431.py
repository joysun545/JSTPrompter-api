"""Whole-word display rows over the unchanged V043 matcher and follow guards.

Ten readable characters is a frontend layout target. A complete word/model
may exceed it; this adapter validates that exact raw row without normalizing
its temporary validation pieces as independent semantic text.
"""
from __future__ import annotations

from speech.display_alignment_v043 import (
    DisplayLayout as _V043DisplayLayout, DisplayMatcherView as _V043DisplayMatcherView, _letters,
)

from speech.display_follow_v043 import DisplayFollowRecoveryBridge as _V043DisplayFollowRecoveryBridge

MAX_RAW_ROW_CHARS = 4096


class DisplayLayout(_V043DisplayLayout):
    def __init__(self, alignment_lines, display_lines):
        if (not isinstance(display_lines, (list, tuple)) or not display_lines
                or len(display_lines) > 12000
                or any(not isinstance(line, str) or not 1 <= len(line) <= MAX_RAW_ROW_CHARS
                       or _letters(line) < 1 for line in display_lines)):
            raise ValueError("Display rows must contain readable text within the raw-size limit")
        original = list(display_lines)
        if all(_letters(line) <= 10 for line in original):
            super().__init__(alignment_lines, original)
            return
        # Reuse every accepted semantic/numeric/NFKC invariant. These bounded
        # pieces exist only for constructor validation, never as runtime rows.
        bounded = []
        for line in original:
            buffer, count = '', 0
            for char in line:
                readable = _letters(char)
                if readable and count == 10:
                    bounded.append(buffer)
                    buffer, count = '', 0
                buffer += char
                count += readable
            if buffer:
                bounded.append(buffer)
        super().__init__(alignment_lines, bounded)
        self.display_lines = original
        self.raw_starts, self.raw_ends, offset = [], [], 0
        for line in original:
            self.raw_starts.append(offset)
            offset += len(line)
            self.raw_ends.append(offset)
        self.starts = [self.canonical_at_raw(value) for value in self.raw_starts]
        self.ends = [self.canonical_at_raw(value) for value in self.raw_ends]
        self.norm_lines = [self.script[start:end] for start, end in zip(self.starts, self.ends)]
        assert ''.join(self.norm_lines) == self.script


class DisplayMatcherView(_V043DisplayMatcherView):
    def __init__(self, alignment_lines, display_lines, *, layout=None, inner=None):
        super().__init__(alignment_lines, display_lines,
                         layout=layout if layout is not None else DisplayLayout(alignment_lines, display_lines),
                         inner=inner)


class DisplayFollowRecoveryBridge(_V043DisplayFollowRecoveryBridge):
    def __init__(self, lines, matcher, controller, progress_epoch_prefix='reading'):
        # A numeric atom longer than ten readable raw characters necessarily
        # crossed rows under V043. Keeping that atom on one complete word row
        # must not silently discard its existing complete-value proof gate.
        raw = ''.join(matcher.alignment_lines)
        self._word_quantity_spans = {(c0, c1) for c0, c1, r0, r1, _ in matcher.layout.numeric_groups
                                     if _letters(raw[r0:r1]) > 10}
        super().__init__(lines, matcher, controller, progress_epoch_prefix=progress_epoch_prefix)

    def _missing_atomic_number(self, matcher, *, allow_cached=True):
        proven = self._complete_numbers(matcher)
        if allow_cached:
            proven |= self._verified_numeric
        layout, display = self.matcher.layout, self.controller.display_line
        for c0, c1, r0, r1, _ in layout.numeric_groups:
            first, last = layout.raw_row_for(r0), layout.raw_row_for(max(r0, r1-1))
            guarded = first < last or (c0, c1) in self._word_quantity_spans
            if (guarded and display <= last and
                    (first <= display or matcher.cursor > c0) and (c0, c1) not in proven):
                return {'canonical_span':[c0,c1], 'raw_span':[r0,r1],
                        'reason':'unverified_display_atomic_quantity'}
        return None
