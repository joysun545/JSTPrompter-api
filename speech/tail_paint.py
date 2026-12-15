"""Delay a trailing glyph supported only by a target deletion.

This layer consumes copies *after* the guide, terminal and lexical decisions.
It never writes to a matcher, controller, recovery proof or reading tracker.
"""
from dataclasses import dataclass

from speech.display_alignment_v0439 import MAX_CONTEXT_AGE, _native, _public
from speech.lexical_paint import _ordinary
from speech.protected_spans_v0435 import ProtectionMap


def _identity(packet, event):
    frame = packet['presentation']
    owner = _public(event['event_id'], f"{frame['session_id']}:{frame['seek_count']}", event['kind'])
    if (owner and owner[2] == packet['seq'] and event['is_final'] == (owner[3] == 'endpoint')
            and event.get('text_mode', 'delta') == 'delta'):
        return owner
    return None


@dataclass
class _Pending:
    cursor: int
    missing: str
    anchor: str
    generation: int
    seq: int
    transcript: str
    since: float
    anchored: bool
    recent: str = ''
    direct: bool = True

    def confirm(self, packet, voice_rms):
        # Windows are 3 packets apart. An endpoint can also be delivered
        # alongside an empty window. Silence by itself is never a receipt.
        for event in packet['asr_events']:
            owner = _identity(packet, event)
            if not owner:
                self.direct, self.recent = False, ''
                return False
            _, generation, seq, kind = owner
            delta = event['asr_delta']
            now = event['capture_time_sec']
            contiguous = (generation == self.generation and 0 <= now-self.since <= MAX_CONTEXT_AGE and
                          (seq-self.seq == 3 if kind == 'window' else 0 <= seq-self.seq <= 3)
                          and event['transcript'] == self.transcript + delta)
            if not contiguous:
                self.direct, self.recent, self.since = False, '', now
            self.generation, self.seq, self.transcript = generation, seq, event['transcript']
            if not delta:
                continue
            endpoint = kind == 'endpoint'
            if endpoint:
                # A genuine ASR endpoint may complete a voiced partial word
                # during a pause. It must never start or infer one.
                # For a one-letter gap, the voiced prefix can be part of the
                # opening window itself. Verify its exact source in _gap.
                voiced = self.recent or (self.direct and self.anchored)
                if not packet['endpoint'] or not voiced or len(delta) != 1:
                    return False
            elif not voice_rms <= event['window_rms'] <= 1:
                self.direct, self.recent = False, ''
                continue
            joined = self.recent + delta
            if self.direct:
                if joined.startswith(self.missing):
                    return True
                self.direct = self.missing.startswith(joined)
            # After a wrong word or a new segment, only a fresh, unambiguous
            # re-reading of the full anchor can restore the same position.
            if self.anchor and joined.endswith(self.anchor):
                return True
            self.recent = joined[-max(len(self.anchor), len(self.missing)):]
        return False


def _gap(packet, view, matched, previous, voice_rms, *, partial=False):
    base, frame = packet['reading_progress'], packet['presentation']
    recovery, end = packet['follow_recovery'], base['cursor']
    if (previous is None or not 1 <= end-previous['cursor'] <= (6 if partial else 1)
            or base['epoch'] != previous['epoch']
            or not base['fresh'] or not base['advanced'] or base['source'] != 'committed'
            or packet['final'] or packet['endpoint'] or not packet['reading_advanced']
            or packet['matcher_reason'] != 'row_fuzzy_recovery_v042'
            or len(packet['asr_events']) != 1 or not packet['controller'].get('speech_active')
            or frame.get('action') != 'base' or frame.get('failure') or frame['reset']
            or frame['cursor'] != end or frame['epoch'] != base['epoch']
            or recovery['mode'] != 'forward' or recovery['following_local']
            or recovery['atomic_quantity_gate'] or recovery['atomic_display_span']
            or recovery['evidence_source'] != 'committed_aligned_support'
            or matched is None or not matched.advanced or matched.numeric_conflicts):
        return None
    event, m = packet['asr_events'][0], view.inner
    owner = _identity(packet, event)
    if (not owner or owner[3] != 'window' or not voice_rms <= event['window_rms'] <= 1
            or not event['asr_delta'] or m.last_event_mode != 'delta'
            or not (end == packet['reading_cursor'] == matched.cursor == matched.candidate_end == m.cursor)
            or m.raw_transcript != event['transcript'] or m.transcript != event['alignment_transcript']):
        return None
    # Require the last query character to match exactly, then 1–2 deletions
    # with no further query input. A substitution is not a deletion.
    q, start = len(m.transcript), end
    for op in reversed(m._path):
        if op != (q, q, start-1, start, False):
            break
        start -= 1
    if not 1 <= end-start <= 2 or start < 1 or q < 1:
        return None
    suffix = m._path[-(end-start+1):]
    if (suffix[0] != (q-1, q, start-1, start, True) or m.transcript[-1] != m.script[start-1]
            or event['asr_delta'][-1] != m.script[start-1]
            or [_native(o) for a,b,o in m._source_event_spans if a <= q-1 < b] != [owner]):
        return None
    layout = view.layout
    row = layout.semantic_row_for(end-1)
    left = layout.semantic_starts[row]
    if start <= left:
        return None
    mapping = layout.semantic_maps[row]
    raw = mapping.raw[:mapping.raw_count(end-left)].rstrip('，。！？、；：.,!?:;')
    tail = m.script[start-1:end]
    if not _ordinary(tail) or not raw.endswith(tail):
        return None
    protected = ProtectionMap(mapping.raw)
    if protected.positions.intersection(range(start-1-left, end-left)):
        return None
    if end > previous['cursor']+1:
        # A fuzzy advance can contain a real match followed by an unspoken
        # target character. Keep everything through the last exact match.
        # The one-character adjustment must be one raw Han glyph on this
        # very row, outside quantities, identifiers and the final boundary.
        first, line = previous['cursor'], previous['line_index']
        begin = previous['raw_char_count']
        finish = begin + end-first
        if (not first < start == end-1 < layout.ends[line] or first < left
                or layout.canonical_at_raw(layout.raw_starts[line]+begin) != first
                or matched.candidate_rejection or matched.candidate_start > first
                or not _ordinary(m.script[first:end])
                or layout.display_lines[line][begin:finish] != m.script[first:end]
                or protected.positions.intersection(range(first-left, end-left))):
            return None
    # Use the shortest unique literal suffix with at least four characters
    # for an independent correction, never a lone letter from another segment.
    anchor = ''
    for size in range(4, min(8, end-left)+1):
        key = m.script[end-size:end]
        if (not _ordinary(key) or not raw.endswith(key)
                or protected.positions.intersection(range(end-size-left, end-left))):
            break
        if m.script.find(key) == m.script.rfind(key):
            anchor = key
            break
    anchored = False
    if end == layout.total_chars and not anchor:
        return None
    if anchor and end-start == 1:
        prefix = [(q-i, q-i+1, start-i, start-i+1, True)
                  for i in range(len(anchor)-1, 0, -1)]
        previous_owner = (*owner[:2], owner[2]-3, 'window')
        anchored = (m.raw_transcript.endswith(anchor[:-1]) and m._path[-len(anchor):-1] == prefix
                    and all([_native(o) for a,b,o in m._source_event_spans if a <= j < b]
                            in ([owner], [previous_owner]) for j in range(q-len(prefix), q)))
        # If an isolated endpoint could not be verified later, leave the
        # existing terminal mechanism in charge from the start.
        if end == layout.total_chars and not anchored:
            return None
    return _Pending(end, tail[1:], anchor, owner[1], owner[2], event['transcript'],
                    event['capture_time_sec'], anchored)


class TailPaint:
    def __init__(self, enabled=True, *, partial=False):
        self.partial = partial
        self.partial_count = 0
        self.enabled = enabled
        self.previous = self.pending = self.failure = self.last = None
        self.deferred = self.confirmed = self.caught_up = 0

    def _project(self, packet, view, matched, voice_rms):
        base = packet['reading_progress']
        if base['reset'] or (self.previous and base['epoch'] != self.previous['epoch']):
            self.pending = None
            return base
        if self.pending and base['cursor'] != self.pending.cursor:
            # Release the previous hold. A new fuzzy advance can itself
            # contain a trailing deletion when a word arrives in pieces.
            self.caught_up += 1
            self.pending = None
            if not self.partial:
                return base
        if self.pending:
            if not packet['final'] and self.pending.confirm(packet, voice_rms):
                self.confirmed += 1
                self.pending = None
                return dict(base, source='committed', advanced=True, fresh=True)
        else:
            self.pending = _gap(packet, view, matched, self.previous, voice_rms, partial=self.partial)
            if not self.pending:
                return base
            self.deferred += 1
            self.last = dict(seq=packet['seq'], cursor=self.pending.cursor,
                             missing_count=len(self.pending.missing))
            if self.pending.cursor > self.previous['cursor']+1:
                self.partial_count += 1
                count = self.previous['raw_char_count'] + base['cursor']-1-self.previous['cursor']
                return dict(self.previous, cursor=base['cursor']-1, raw_char_count=count,
                            source='committed', advanced=True, fresh=True, reset=False)
        # Preserve the exact prior raw display coordinates across punctuation
        # and row boundaries. In particular, never roll back a confirmed glyph.
        return dict(self.previous, source='hold', advanced=False, fresh=False, reset=False)

    def publish(self, packet, view, matched, voice_rms):
        base = packet['reading_progress']
        if self.enabled:
            paint = base
            if not self.failure:
                try:
                    paint = self._project(packet, view, matched, voice_rms)
                except Exception as exc:
                    self.failure = type(exc).__name__
            if self.failure and self.pending:
                # A broken optional check must not turn a buffering tick into
                # a forward jump. Rejoin baseline on a real advance or reset.
                if (not base['reset'] and self.previous and base['epoch'] == self.previous['epoch']
                        and base['cursor'] == self.pending.cursor):
                    paint = dict(self.previous, source='hold', advanced=False, fresh=False, reset=False)
                else:
                    self.pending = None
            if paint is not base:
                packet['reading_progress'] = dict(paint)
                packet['presentation']['cursor'] = paint['cursor']
                packet['follow_recovery']['reading_progress'] = dict(paint)
                for event in packet['asr_events']:
                    if 'follow_input' in event:
                        event['follow_input']['reading_progress'] = dict(paint)
            self.previous = dict(paint)
        packet['follow_recovery']['tail_paint'] = dict(
            enabled=self.enabled, failure=self.failure, deferred_count=self.deferred,
            partial_count=self.partial_count,
            confirmed_count=self.confirmed, caught_up_count=self.caught_up,
            pending=self.pending is not None, last_application=self.last)
