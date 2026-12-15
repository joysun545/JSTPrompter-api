"""P7 guide policy. A turn never supplies evidence for matching or painting."""
import re

from speech.cue_controller_v0423 import ShortEvidenceCueControllerV0423
from speech.row_evidence_v0423 import RowEvidenceTracker
from speech.display_alignment_v0439 import _native


class RecoveryEvidence(RowEvidenceTracker):
    """Recover one row when the new row already has its own independent proof."""

    def observe(self, matcher, matched, display_row, inference_event=None, **kw):
        frame = super().observe(matcher, matched, display_row, inference_event, **kw)
        row = int(display_row) + 1
        if (frame['reason'] not in ('needs_new_current_coverage_or_adjacent_prefix',
                                  'unverified_numeric_token')
                or row >= len(self.lines) or not frame['support_positions']
                or frame['numeric_conflicts'] or frame['ambiguous']
                or not kw.get('active_audio') or kw.get('revision') or kw.get('endpoint')
                or not inference_event or inference_event.get('kind') != 'window'
                or inference_event.get('is_final') is not False
                or matched is None or matched.candidate_line_index != row
                or matched.numeric_conflicts or len(self._query_events) < 2):
            return frame
        start, end = matcher.starts[row], frame['reading_cursor']
        prefix = matcher.script[start:end]
        if (not 6 <= len(prefix) <= 7 or end > matcher.ends[row]
                or frame['next_support_positions'] != list(range(start, end))
                or end-1 not in frame['fresh_target_positions']
                or not re.fullmatch(r'[a-z一-鿿]+', prefix)
                or matcher.script.find(prefix) != matcher.script.rfind(prefix)
                or (prefix[-1].isascii() and end < len(matcher.script)
                    and matcher.script[end].isascii())):
            return frame
        # Previous and current physical query windows must both own exact
        # characters on this same path. Older accumulated support is insufficient.
        witnesses = self._rows[row]['witnesses']
        previous, current = self._query_events[-2:]
        if (previous['end'] != current['start'] or previous['identity'] == current['identity']
                or any(event['identity'] not in witnesses for event in (previous, current))):
            return frame
        owners = [_native(token, 'window') for lo, hi, token in matcher._source_event_spans
                  if hi > previous['start'] and lo < current['end']]
        if (len(owners) != 2 or not all(owners)
                or owners[1] != (*owners[0][:2], owners[0][2]+3, 'window')
                or owners[1] != _native(inference_event.get('event_id', [])[1:], 'window')):
            return frame
        path = {t:q for q, q1, t, t1, exact in matcher._path
                if exact and q1 == q+1 and t1 == t+1 and start <= t < end}
        last = path.get(end-1, -1)
        first = last-len(prefix)+1
        if (not 0 <= first < current['start'] <= last < current['end']
                or any(path.get(t) != first+t-start for t in range(start, end))
                or matcher.transcript[first:last+1] != prefix):
            return frame
        # Folding can make two different raw spellings appear identical.
        # At most one trailing uncommitted Han syllable is allowed.
        raw = matcher.raw_transcript.lower()
        if raw.endswith(prefix) or (raw and '一' <= raw[-1] <= '鿿' and raw[:-1].endswith(prefix)):
            frame['independent_next_prefix'] = True
        return frame


class RhythmicCueController(ShortEvidenceCueControllerV0423):
    def _qualified_short_row(self, proof, line, pos, fresh, speech_active, conf, evidence):
        if super()._qualified_short_row(proof, line, pos, fresh, speech_active, conf, evidence):
            return True
        if (not isinstance(proof, dict) or proof.get('independent_next_prefix') is not True
                or not fresh or not speech_active or self.resume_pending
                or conf < .80 or evidence < 5 or line+1 >= len(self.lines)
                or proof['row_index'] != line or proof['reading_cursor'] != pos
                or proof['numeric_conflicts'] or proof['ambiguous']):
            return False
        self._last_short_reason = 'independent_next_prefix'
        return True

    def _cadence_should_hold(self, now, switch_ready, **kw):
        if super()._cadence_should_hold(now, switch_ready, **kw):
            return True
        # Only delay a prediction. Waiting after the last confirmed glyph
        # could strand a completed row when no more voiced packets arrive.
        if (switch_ready and self._last_switch_time is not None
                and 0 <= now-self._last_switch_time < .90
                and kw['fresh'] and kw['trusted'] and kw['speech_active']
                and not kw['resume_guard'] and kw['pos'] < self.ends[kw['line']]):
            self._cadence_hold_count += 1
            self._last_cadence_cause = 'defer_early_prediction'
            return True
        return False
