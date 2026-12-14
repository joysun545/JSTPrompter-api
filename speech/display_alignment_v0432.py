"""One verified ordinary terminal character may complete its paint frame.

All recognition, endpoint, stop and P2.6 behavior is inherited unchanged.
The matcher wrapper retains only a read-only final-character proof before the
existing endpoint_boundary clears physical sources. The bridge consumes it
only after the original controller update and changes paint state alone.
"""
from __future__ import annotations

import json
import unicodedata

from speech.alignment_v0411 import normalize_alignment
from speech.display_alignment_v0431 import (
    DisplayLayout, DisplayMatcherView as _V0431MatcherView,
    DisplayFollowRecoveryBridge as _V0431Bridge,
)
from speech.reading_progress_v0423 import _event_identity


def _identity(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _model_identity(value):
    # Existing service IDs differ only by their leading public session ID:
    # matcher=(seek,cache,seq,kind), event=[session,seek,cache,seq,kind].
    if isinstance(value, (list, tuple)) and len(value) == 5 and isinstance(value[0], str):
        value = value[1:]
    return _identity(value)


class DisplayMatcherView(_V0431MatcherView):
    def __init__(self, *args, **kwargs):
        self._terminal_paint_proof = None
        super().__init__(*args, **kwargs)

    def seek(self, index):
        self._terminal_paint_proof = None
        return super().seek(index)

    def add_event(self, text, mode='delta', event_id=None):
        self._terminal_paint_proof = None
        before, raw_before = self.cursor, self.raw_transcript
        result = super().add_event(text, mode=mode, event_id=event_id)
        total = len(self.script)
        kind = event_id[-1] if isinstance(event_id, (tuple, list)) and event_id else None
        if (mode != 'delta' or kind != 'endpoint' or before != total-1
                or total < 2 or not result.advanced or result.cursor != total
                or result.candidate_end != total or float(result.confidence or 0) < 1.0
                or self.last_event_mode != 'delta' or self.last_event_fresh_chars != 1
                or not isinstance(text, str) or normalize_alignment(text) != self.script[-1:]
                or self.raw_transcript != raw_before + text):
            return result
        # Never use this exception to finish a digit/quantity or one part of a
        # compatibility expansion. The last raw readable atom is one letter.
        groups = [g for g in self.layout.groups if g[0] == total-1 and g[1] == total and g[4]]
        if len(groups) != 1:
            return result
        _, _, r0, r1, value = groups[0]
        raw_script = ''.join(self.alignment_lines)
        glyph = raw_script[r0:r1]
        if (len(glyph) != 1 or not unicodedata.category(glyph).startswith('L')
                or unicodedata.normalize('NFKC', glyph).lower() != self.script[-1:]
                or any(c0 <= total-1 < c1 for c0, c1, *_ in self.layout.numeric_groups)):
            return result
        support, conflicts = self._supported(self._path)
        query = len(self.transcript)-1
        native = _identity(event_id)
        physical = any(lo <= query < hi and identity == native
                       for lo, hi, identity in self._source_event_spans)
        if (conflicts or getattr(result, 'numeric_conflicts', [])
                or (query, total-1) not in support or not physical):
            return result
        self._terminal_paint_proof = {
            'matched': result, 'before': before, 'raw_before': raw_before,
            'raw_after': self.raw_transcript, 'canonical_after': self.transcript,
            'delta': text, 'model_identity': _model_identity(event_id),
        }
        return result


class DisplayFollowRecoveryBridge(_V0431Bridge):
    def __init__(self, *args, **kwargs):
        self._terminal_paint_context = None
        super().__init__(*args, **kwargs)

    def _context_matches(self, context, frame):
        tracker = self.reading_progress_tracker.tracker
        last = len(self.lines)-1
        total = len(self.matcher.script)
        return bool(context and not self._following_local
            and self.controller.display_line == last
            and frame.get('line_index') == last and frame.get('raw_char_count', 0) > 0
            and frame.get('epoch') == context['epoch'] == tracker.epoch
            and frame.get('cursor') == tracker.cursor == tracker.committed_cursor == total-1
            and tracker._last_basis == context['basis'] == id(self.matcher.inner))

    def _complete_terminal_paint(self, matched, event, cue, prior, unique):
        context = self._terminal_paint_context
        proof = self.matcher._terminal_paint_proof
        tracker = self.reading_progress_tracker.tracker
        frame = self.last_reading_progress
        last, total = len(self.lines)-1, len(self.matcher.script)
        if (not unique or event.get('kind') != 'endpoint' or event.get('is_final') is not True
                or event.get('text_mode', 'delta') != 'delta'
                or not self._context_matches(context, prior)
                or not self._context_matches(context, frame)
                or proof is None or proof['matched'] is not matched
                or proof['raw_before'] != context['raw']
                or event.get('asr_delta') != proof['delta']
                or event.get('transcript') != proof['raw_after']
                or self.matcher.raw_transcript != proof['raw_after']
                or self.matcher.transcript != proof['canonical_after']
                or _model_identity(event.get('event_id')) != proof['model_identity']
                or cue.display_line_index != last or cue.switched
                or cue.transition_count_this_update != 0
                or self.reading_cursor != total or self.matcher.cursor != total
                or self._missing_atomic_number(self.matcher)):
            return
        public_id = event.get('event_id')
        if isinstance(public_id, (list, tuple)) and len(public_id) == 5:
            if self.progress_epoch_prefix != str(public_id[0]) + ':' + str(public_id[1]):
                return  # A proof from another session/seek cannot paint here.
        # Only the independent color tracker changes. No matcher cursor,
        # controller value, cue, event or page authorization is assigned.
        tracker.cursor = tracker.committed_cursor = total
        tracker._prefix_row = tracker._row_for(total)
        completed = {**frame, 'cursor':total, 'line_index':last,
            'raw_char_count':len(self.lines[last]), 'raw_line_length':len(self.lines[last]),
            'advanced':True, 'fresh':True, 'reset':False, 'source':'committed'}
        # New dictionaries keep already acknowledged payloads immutable.
        self.reading_progress_tracker.last_frame = dict(completed)
        self.last_reading_progress = completed

    def update(self, matched, now, rms, inference_event=None, endpoint=False):
        event = inference_event if isinstance(inference_event, dict) else {}
        identity = _event_identity(event)
        unique = identity is not None and identity not in self._seen_events
        prior = dict(self.last_reading_progress)
        boundary = bool(endpoint or event.get('is_final') or event.get('kind') in ('endpoint', 'stop'))
        cue = super().update(matched, now, rms, inference_event, endpoint)
        if boundary:
            self._complete_terminal_paint(matched, event, cue, prior, unique)
            self._terminal_paint_context = None
            self.matcher._terminal_paint_proof = None
            return cue
        frame, tracker = self.last_reading_progress, self.reading_progress_tracker.tracker
        if (unique and event.get('kind') == 'window' and event.get('text_mode', 'delta') == 'delta'
                and not self._following_local and frame.get('source') == 'committed'
                and frame.get('advanced') is True and frame.get('fresh') is True
                and frame.get('reset') is False and frame.get('raw_char_count', 0) > 0
                and frame.get('cursor') == tracker.committed_cursor == len(self.matcher.script)-1
                and frame.get('line_index') == self.controller.display_line == len(self.lines)-1
                and tracker._last_basis == id(self.matcher.inner)):
            self._terminal_paint_context = {'epoch':frame['epoch'],
                'basis':id(self.matcher.inner), 'raw':self.matcher.raw_transcript}
        elif (self._terminal_paint_context and (
                not self._context_matches(self._terminal_paint_context, frame)
                or self.matcher.raw_transcript != self._terminal_paint_context['raw']
                or event.get('text_mode') == 'tail_revision')):
            self._terminal_paint_context = None
        return cue
