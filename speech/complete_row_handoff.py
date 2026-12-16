"""A single presentation-only opportunity after a confirmed local reread.

The reading cursor is exclusive. At the end of row G+1 it already points
at G+2, which is not evidence that any part of G+2 has been spoken.
"""
import json
import math
import re
import unicodedata

from speech.presentation_evidence_v0438 import _digest, _native
from speech.protected_spans_v0435 import ProtectionMap


KIND = 'verified_next_row_v1'
WINDOW = .6


def _witnesses(matcher, observer, identity, prefix, delta):
    """Bind every local character to the same native, consecutive ASR windows."""
    spans = observer._source_event_spans
    count = len(spans)
    if not 2 <= count <= len(prefix) or len(matcher._source_event_spans) < count:
        return None
    offset = len(matcher.transcript) - len(prefix)
    native = matcher._source_event_spans[-count:]
    cursor = 0
    for i, (left, right, owner) in enumerate(spans):
        start, end, source = native[i]
        # The local matcher JSON-encodes an already serialized public ID.
        try:
            local = json.loads(json.loads(owner))
        except (TypeError, ValueError):
            return None
        expected = [*identity[:3], identity[3] - 3*(count-1-i), 'window']
        if (left != cursor or not left < right <= len(prefix)
                or (start, end) != (offset+left, offset+right)
                or local != expected or _native(source) != tuple(expected[1:])):
            return None
        cursor = right
    if cursor == len(prefix) and spans[-1][0] == cursor-len(delta):
        return count
    return None


def _exact_window(p, b, cue, event, now, start, end):
    m, o, row, progress = b.matcher, b._observer, b.last_row_evidence, b.last_reading_progress
    pos = b.reading_cursor
    identity = event.get('event_id')
    delta = event.get('asr_delta')
    if (not isinstance(identity, (list, tuple)) or len(identity) != 5
            or (identity[0], identity[1]) != (p._session, p._seek) or not _native(identity[1:])
            or event.get('kind') != 'window' or event.get('is_final') is not False
            or event.get('text_mode', 'delta') != 'delta' or event.get('capture_time_sec') != now
            or event.get('padding_samples') != 0 or event.get('captured_samples') != round(getattr(b, "window_seconds", WINDOW)*16000)
            or event.get('input_samples') != event.get('captured_samples')
            or not delta or not isinstance(delta, str) or not 0 < event.get('window_rms', 0) <= 1
            or event.get('transcript') != m.raw_transcript
            or event.get('alignment_transcript') != m.transcript
            or not cue.fresh_match or not cue.resume_reacquire_match or cue.trusted_match
            or not b.last_input_advanced or b.last_input_confidence != 1
            or b.last_input_evidence_source != 'reread:committed_aligned_support'
            or not progress['fresh'] or not progress['advanced'] or progress['source'] != 'committed'
            or progress['cursor'] != pos or not start+4 <= pos <= end):
        return None
    width = pos-start
    prefix = m.script[start:pos]
    if (not prefix.endswith(delta) or not m.raw_transcript.endswith(prefix)
            or not m.transcript.endswith(prefix) or o.raw_transcript != prefix or o.transcript != prefix
            or b.last_input_evidence_chars != width or not row or row['ambiguous']
            or row['numeric_conflicts'] or row['reading_cursor'] != pos
            or row['basis_id'] != str(id(o)) or row['row_index'] != p._visible
            or row['next_row_index'] != p._visible+1 or row['fresh_query_span'] != [width-len(delta), width]
            or row['next_support_positions'] != list(range(start, pos))
            or row['fresh_target_positions'] != list(range(pos-len(delta), pos))
            or o._path != [(i, i+1, start+i, start+i+1, True) for i in range(width)]):
        return None
    return _witnesses(m, o, identity, prefix, delta)


def offer(p, b, cue, frame, pending, *, now, rms, event, endpoint):
    """Return (pending prefix, grant). Nothing survives a failed check."""
    window = getattr(b, "window_seconds", WINDOW)
    reject = (None, None)
    c, m, guide = b.controller, b.matcher, cue.display_line_index
    if (endpoint or p._lead or p._stopped or p._failure or p.handoff_failure or not p.ledger.active
            or p._visible != guide or frame['changed'] or guide+2 >= len(m.starts)
            or not b._following_local or not b._epoch_rebased or not b._observer
            or b._event_requires_context_reset or b.last_atomic_gate or not cue.speech_active
            or cue.pause_transition or cue.switched or not math.isfinite(now)
            or rms is None or not 0 <= rms <= 1
            or c._cadence_until is not None and now < c._cadence_until):
        return reject
    start, end = m.starts[guide+1], m.ends[guide+1]
    length = end-start
    if not 5 <= length <= 7 or length >= c.min_match_evidence or end != m.starts[guide+2]:
        return reject
    scope = (p._session, p._seek, p._epoch, p._layout_hash, guide, start, end,
             id(b._observer), c.resume_events)
    if pending:
        elapsed = now-pending['time']
        if (scope != pending['scope'] or frame['action'] != 'base'
                or not 0 < elapsed <= window+1e-6):
            return reject
        if event is None:
            # Buffering can preserve a prefix, never complete it.
            if (cue.resume_guard and cue.resume_confirmation_count == 1
                    and b.reading_cursor == pending['cursor'] and elapsed < window-1e-6):
                return pending, None
            return reject
    # Use the same wire precision as the browser on threshold edges.
    rms = round(rms, 6)
    if not event or rms == 0:
        return reject
    count = _exact_window(p, b, cue, event, now, start, end)
    if not count:
        return reject
    identity = list(event['event_id'])
    row = b.last_row_evidence
    progress = b.last_reading_progress
    if not pending:
        rebase = b._last_rebase
        word = m.script[start:end]
        tail = m.display_lines[guide+1][len(word):]
        if (not cue.resume_guard or cue.resume_confirmation_count != 1 or not c.resume_pending
                or cue.reason != 'resume_wait_fresh_match' or cue.cue_state != 'FOLLOW_CURRENT'
                or b.reason != 'fresh_visible_row_rebase' or not rebase or rebase['display_row'] != guide
                or rebase['highwater'] != end or not progress['reset'] or b.reading_cursor >= end
                or progress['line_index'] != guide+1 or progress['raw_char_count'] != b.reading_cursor-start
                or min(rms, event['window_rms']) < c.speech_on_rms or cue.pause_duration_sec != 0
                or any(not (ch.isspace() or unicodedata.category(ch).startswith('P')) for ch in tail)
                or not re.fullmatch(r'[\u3400-\u9fff]+', word) or not m.display_lines[guide+1].startswith(word)
                or m.script.find(word) != start or m.script.rfind(word) != start):
            return reject
        target = ProtectionMap(''.join(m.alignment_lines))
        if target.canonical != m.script or target.positions.intersection(range(start, end)):
            return reject
        return dict(scope=scope, time=now, identity=identity, cursor=b.reading_cursor,
                    epoch=row['epoch'], count=count, audio=rms, window=event['window_rms']), None

    # Only the next window of this same recovery may finish the exact row.
    prior = pending['identity']
    if (identity[:3] != prior[:3] or identity[3] != prior[3]+3 or count != pending['count']+1
            or not math.isclose(elapsed, window, abs_tol=1e-6) or row['epoch'] != pending['epoch']
            or b.reading_cursor != end or m.cursor != end or end-pending['cursor'] != len(event['asr_delta'])
            or progress['reset'] or progress['line_index'] != guide+2 or progress['raw_char_count'] != 0
            or cue.resume_guard or cue.resume_confirmation_count != 2 or c.resume_pending
            or cue.recovery_status != 'recovered' or cue.reason != 'reject_low_confidence_or_evidence'
            or not cue.switch_candidate or cue.cue_state != 'PREPARE_NEXT'
            or cue.preparing_line_index != guide+1 or cue.transition_count_this_update != 1
            or cue.state_transition != 'FOLLOW_CURRENT->PREPARE_NEXT'
            or not 0 <= cue.pause_duration_sec < window):
        return reject
    # A decaying last syllable can finish one character only. No prediction.
    quiet = min(rms, event['window_rms']) <= c.prediction_min_rms or cue.pause_duration_sec > 0
    if quiet and (pending['cursor'] != end-1 or event['window_rms'] <= rms):
        return reject
    proof = dict(kind=KIND, prior_event_id=prior, event_id=identity, guide=guide,
                 read_row=guide+1, reading_cursor=end, boundary=end, start=start,
                 prefix_cursor=pending['cursor'], support=end-start, witnesses=count,
                 capture_time_sec=now, prior_capture_time_sec=pending['time'],
                 prior_audio_rms=pending['audio'], prior_window_rms=pending['window'],
                 epoch=p._epoch, layout_hash=p._layout_hash)
    return None, {**proof, 'proof_id': _digest(proof)}
