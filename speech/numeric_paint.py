"""P6: resume colour past a disputed integer without confirming the integer.

Only the outgoing paint frame is projected. The matcher and its original
numeric conflict, cue decisions and previous paint mechanisms remain intact.
A client must understand the exclusion list before receiving a projection.
"""
from collections import deque
import re

from speech.alignment_v0411 import normalize_alignment
from speech.reading_progress_v0423 import _NUMERIC_TOKEN
from speech.display_alignment_v0439 import _native
from speech.lexical_paint import _ordinary
from speech.tail_paint import _identity

# Restrict the new path to a standalone, unsplit integer followed by an
# ordinary Chinese counter. No model numbers, signs, decimals or unit folding.
_INTEGER = re.compile(r'(?:0|[1-9][0-9]{0,8})')
_COUNTERS = frozenset('台件套辆个份批组张位人本支箱包条项次只块名家')
_CONTEXT = re.compile(r'(?:编号|序号|型号|序列|代码|批号|版本|编码|货号|第|负|正|点)$')
_SEPARATORS = '，。！？；：、,!?;:'
_MAX_GAPS = 32


def _frontier(layout, cursor):
    row = layout.semantic_row_for(cursor)
    amount = layout.semantic_maps[row].raw_count(cursor-layout.semantic_starts[row])
    return layout.raw_frontier(row, amount)


def _span(view, start, end, minimum):
    """Map a single disputed quantity to raw screen offsets, never by search."""
    layout = view.layout
    numbers = [g for g in layout.numeric_groups if g[0] < end and g[1] > start]
    if len(numbers) != 1:
        return None
    left, right, raw_start, raw_end, value = numbers[0]
    if (not _INTEGER.fullmatch(value) or not 0 <= left-start <= 6
            or not minimum <= end-right <= view.suffix_window):
        return None
    line = layout.raw_row_for(raw_start)
    if layout.raw_row_for(raw_end-1) != line:
        return None
    raw = ''.join(layout.display_lines)
    prefix = raw[:raw_start]
    if (raw[raw_start:raw_end] != value or raw[raw_end:raw_end+1] not in _COUNTERS
            or _CONTEXT.search(prefix) or (prefix and prefix[-1] not in _SEPARATORS
                                            and not _ordinary(prefix[-1]))):
        return None
    # A quantity cannot be the bridge over another protected identifier.
    if left > start and not _ordinary(layout.script[start:left]):
        return None
    offset = layout.raw_starts[line]
    return left, right, value, dict(line_index=line, start=raw_start-offset, end=raw_end-offset)


def _connected_integer(path, q, t, heard, expected):
    # One complete local alignment may end with a deletion, e.g. 17 / 70.
    # Walk back *inside* those two tokens only. A matching digit is evidence
    # for the location of the conflict, never for the quantity itself.
    q0, t0 = q-len(heard), t-len(expected)
    for a, b, c, d, exact in reversed(path):
        if ((b, d) != (q, t) or a < q0 or c < t0
                or (b-a, d-c) not in ((1, 0), (0, 1), (1, 1))):
            return False
        if exact:
            return b-a == d-c == 1 and heard[a-q0] == expected[c-t0]
        q, t = a, c
    return False


def _prefix_supported(m, held, left, q0):
    """Do not jump over words omitted immediately before the quantity."""
    before = m.transcript[max(m._evidence_floor, q0-9):q0]
    prefix = m.script[held:left]
    if before.endswith(prefix):
        return True
    # A noisy final syllable may be followed by a repetition of the
    # preceding character. Require the entire anchored lead-in, including
    # two characters already read. A deletion is never enough.
    if (len(prefix) < 3 or held < 2 or prefix[-1] in '不无非未勿禁莫没'
            or len(before) < len(prefix)+3):
        return False
    return (before[:-2].endswith(m.script[held-2:left-1])
            and before[-1] == prefix[-2] and _ordinary(before[-2:]))


def _heard_integer(prefix):
    # Bound the raw token scan. Normalization alone would drop punctuation
    # in signed, grouped or decimal quantities and in identifiers.
    lower = max(0, len(prefix)-24)
    tokens = list(_NUMERIC_TOKEN.finditer(prefix, lower))
    if not tokens:
        return None
    token = tokens[-1]
    if (token.end() != len(prefix) or (lower and token.start() == lower)
            or ',' in token.group() or '.' in token.group() or '点' in token.group()
            or token.group()[0] in '-−负'
            or (token.start() and not _ordinary(prefix[token.start()-1]))
            or _CONTEXT.search(prefix[:token.start()])):
        return None
    value = normalize_alignment(token.group())
    return value if _INTEGER.fullmatch(value) else None


def _exact_tail(view, held, span, end, conflict, windows, minimum):
    """Require exact mappings after the number and independent voiced sources."""
    m, layout = view.inner, view.layout
    left, start, expected, _ = span
    tail = m.script[start:end]
    q = len(m.transcript) - len(tail)
    if not _ordinary(tail) or not m.raw_transcript.endswith(tail):
        return False
    raw = ''.join(layout.display_lines)[_frontier(layout, start):_frontier(layout, end)]
    if ''.join(ch for ch in raw if ch not in _SEPARATORS) != tail:
        return False
    heard = _heard_integer(m.raw_transcript[:-len(tail)])
    if not heard or heard == expected or not m.transcript.endswith(heard+tail):
        return False
    q0 = q-len(heard)
    if q0 < m._evidence_floor or not _prefix_supported(m, held, left, q0):
        return False
    path = m._path
    boundary = len(path)-len(tail)
    if conflict:
        # Reject stale pairs, including another occurrence of the same values.
        if (conflict != (heard, expected) or boundary <= 0
                or not _connected_integer(path[:boundary], q, start, heard, expected)):
            return False
    else:
        # With no matching digit, a new path can start at the counter.
        # Only withhold the count on an already advancing native frame.
        anchor = m.script[max(0, left-4):left]
        if (boundary != 0 or left != held or len(anchor) != 4 or not _ordinary(anchor)
                or q0-4 < m._evidence_floor or m.transcript[q0-4:q0] != anchor):
            return False
    if any(op != (q+i, q+i+1, start+i, start+i+1, True)
           for i, op in enumerate(path[boundary:])):
        return False
    owners = []
    for lo, hi, token in m._source_event_spans:
        owners.extend([_native(token, 'window')] * max(0, min(hi, q+len(tail))-max(lo, q)))
    # Re-derive the suffix from the recorded raw deltas. Duplicate events,
    # a correction of the ASR tail or audio from a prior seek cannot qualify.
    remaining = len(tail)
    expected_owners = []
    for owner, delta in reversed(windows):
        n = min(remaining, len(delta))
        if delta[-n:] != tail[remaining-n:remaining]:
            return False
        expected_owners[:0] = [owner]*n
        remaining -= n
        if not remaining:
            break
    # After a quiet interval only a new, independently unique stretch
    # of voiced text can reconnect. The entire path above must still match.
    suffix = tail[remaining:]
    return (len(suffix) >= minimum and m.script.find(suffix) == m.script.rfind(suffix)
            and len(owners) == len(tail) and len(set(expected_owners)) >= 2
            and owners[remaining:] == expected_owners)


class NumericPaint:
    def __init__(self, enabled):
        self.enabled = enabled
        self.failure = self.last = self.epoch = self.visible = None
        self.previous_cursor = None
        self.count = 0
        self.excluded = []
        self.windows = deque(maxlen=32)
        self.last_window = None

    def _advance(self, packet, view, matched, voice_rms):
        base = packet['reading_progress']
        cue, recovery, frame = packet['controller'], packet['follow_recovery'], packet['presentation']
        if (base['reset'] or packet['final'] or packet['endpoint'] or frame['reset']
                or frame['action'] != 'base' or frame.get('failure')
                or frame['cursor'] != base['cursor'] or frame['epoch'] != base['epoch']
                or recovery['mode'] != 'forward' or recovery['following_local']
                or recovery['atomic_quantity_gate'] or recovery['atomic_display_span']
                or recovery['tail_paint']['pending'] or not cue.get('speech_active')
                or cue['pause_transition'] or cue['resume_guard'] or cue['recovery_status'] != 'normal'):
            self.windows.clear()
            return
        if not packet['asr_events']:
            return
        event = packet['asr_events'][-1]
        owner, delta = _identity(packet, event), event['asr_delta']
        m = view.inner
        if (not owner or owner[3] != 'window' or len(packet['asr_events']) != 1
                or m.raw_transcript != event['transcript'] or m.transcript != event['alignment_transcript']
                or event['capture_time_sec'] != packet['capture_time_sec']):
            self.windows.clear()
            return
        if self.last_window and owner != (*self.last_window[:2], self.last_window[2]+3, 'window'):
            self.windows.clear()
        self.last_window = owner
        if not delta:
            # An empty window grants nothing. A previously proven suffix
            # stays available during continuous speech, not across a pause.
            if not self.visible:
                self.windows.clear()
            return
        if (len(delta) > 12 or not voice_rms <= event['window_rms'] <= 1
                or m.last_event_mode != 'delta' or m.last_event_fresh_chars <= 0):
            self.windows.clear()
            return
        self.windows.append((owner, delta))
        end = packet['reading_cursor']
        if (not packet['reading_advanced'] or not cue['fresh_match']
                or recovery['evidence_source'] != 'committed_aligned_support'
                or matched is None or not matched.advanced or matched.candidate_rejection
                or matched.recovery_mode != 'exact' or matched.recovery_reason != 'exact_primary'
                or not (end == matched.cursor == matched.candidate_end == m.cursor)):
            return
        projecting = base['source'] == 'hold'
        if projecting:
            if (not cue['trusted_match'] or len(matched.numeric_conflicts) != 1
                    or end <= (self.visible or base)['cursor']):
                return
            held, conflict, minimum = base['cursor'], matched.numeric_conflicts[0], 6
        else:
            held, conflict, minimum = self.previous_cursor, None, 5
            if (self.visible or held is None or matched.numeric_conflicts
                    or base['source'] != 'committed' or base['cursor'] != end
                    or not base['fresh'] or not base['advanced']
                    or not m.script[held:held+1].isdigit()):
                return
        candidate = _span(view, held, end, minimum)
        if not candidate:
            return
        mask = candidate[-1]
        if self.visible:
            if self.excluded[-1] != mask:
                return
        elif len(self.excluded) >= _MAX_GAPS or (self.excluded and
                (mask['line_index'], mask['start']) < (self.excluded[-1]['line_index'], self.excluded[-1]['end'])):
            return
        if not _exact_tail(view, held, candidate, end, conflict, self.windows, minimum):
            return
        if projecting:
            layout = view.layout
            raw = _frontier(layout, end)
            line = layout.raw_row_for(raw)
            self.visible = dict(base, cursor=end, line_index=line, raw_char_count=raw-layout.raw_starts[line],
                                raw_line_length=len(layout.display_lines[line]), source='committed',
                                fresh=True, advanced=True)
        if not self.excluded or self.excluded[-1] != mask:
            self.excluded.append(mask)
        self.count += 1
        self.last = dict(seq=packet['seq'], base_cursor=base['cursor'], cursor=end, projected=projecting, **mask)

    def publish(self, packet, view, matched, voice_rms):
        if not self.enabled:
            return
        base = packet['reading_progress']
        if base['reset'] or base['epoch'] != self.epoch:
            self.epoch = base['epoch']
            self.visible = self.last_window = None
            self.windows.clear()
            self.excluded.clear()
        if self.visible:
            if base['cursor'] >= self.visible['cursor']:
                self.visible = None
            else:
                self.visible = dict(self.visible, source='hold', fresh=False, advanced=False)
        if not self.failure:
            try:
                self._advance(packet, view, matched, voice_rms)
            except Exception as exc:
                self.failure = type(exc).__name__
                self.windows.clear()
        self.previous_cursor = (self.visible or base)['cursor']
        # Exclusions live to the end of this epoch, including ordinary
        # catch-up, terminal colour, redraw and stop. Never mutate P3/P5.
        if self.excluded:
            paint = dict(self.visible or base, unconfirmed_numbers=[dict(x) for x in self.excluded])
            packet['reading_progress'] = paint
            packet['presentation']['cursor'] = paint['cursor']
            packet['follow_recovery']['reading_progress'] = dict(paint)
            for event in packet['asr_events']:
                if 'follow_input' in event:
                    event['follow_input']['reading_progress'] = dict(paint)
        packet['follow_recovery']['numeric_paint'] = dict(
            enabled=True, applied_count=self.count, unconfirmed_count=len(self.excluded),
            last_application=self.last, failure=self.failure)
