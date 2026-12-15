"""P6/P7/P8: resume colour past a disputed integer without confirming the integer.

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


def _prefix_supported(m, held, left, q0, extended=False):
    """Do not jump over words omitted immediately before the quantity."""
    before = m.transcript[max(m._evidence_floor, q0-9):q0]
    prefix = m.script[held:left]
    if before.endswith(prefix):
        return True
    # The recognizer can repeat a syllable just before a count or hear
    # the first spoken digit as an extra Han character. Never drop a
    # missing target word, negation or qualifier to obtain this anchor.
    if extended and left >= 4 and left-held <= 4 and len(before) >= 5:
        anchor = m.script[left-4:left]
        if (before[-5:-1] == anchor and _ordinary(anchor+before[-1])
                and before[-1] not in '不无非未勿禁莫没负正点第约近几多少超仅才共'):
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


def _exact_tail(view, held, span, end, conflict, windows, minimum, extended=False):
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
    if q0 < m._evidence_floor or not _prefix_supported(m, held, left, q0, extended):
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
        if extended and len(anchor) == 4 and anchor[0].isdigit() and _ordinary(anchor[1:]):
            # A preceding confirmed count may touch a short connector.
            # Compare the *whole* previous count, never just its last digit.
            earlier = next((g for g in layout.numeric_groups if g[1] == left-3), None)
            prefix = m.raw_transcript[:-len(tail)]
            tokens = list(_NUMERIC_TOKEN.finditer(prefix, max(0, len(prefix)-48)))
            if (not earlier or not tokens or not _INTEGER.fullmatch(earlier[4])
                    or earlier[4] != _heard_integer(prefix[:tokens[-1].start()-3])
                    or not prefix[:tokens[-1].start()].endswith(anchor[1:])):
                return False
            anchor = earlier[4] + anchor[1:]
        elif not _ordinary(anchor):
            return False
        if (boundary != 0 or left != held or len(anchor) < 4
                or q0-len(anchor) < m._evidence_floor or m.transcript[q0-len(anchor):q0] != anchor):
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


def _count_run(view, base, end, conflicts, windows, trailing=False):
    """Prove a split count or several counts by position, not value alone.

    A projection requires path support for every word and correct numeral.
    On a native advance, a literal voiced run may only withhold colour.
    Only a whole, disputed, standalone count can be left unpainted.
    """
    m, layout = view.inner, view.layout
    held = base['cursor']
    groups = [g for g in layout.numeric_groups if g[0] < end and g[1] > held]
    if not groups or len(groups) > 6 or len(windows) < 2:
        return None
    # A native commit already authorized its cursor. In this case we can
    # only withhold a disputed value, using the same five-character suffix
    # as P6. Projecting any new green still needs six.
    minimum = 6 if conflicts else 5
    first, right, offset = groups[0][:3]
    if len(groups) == 1 and held <= first and (conflicts or held == first):
        return None  # P6 already checks this case, including evidence after a quiet window.
    if (not -6 <= held-first < right-first or end-right < minimum
            or end-first > view.suffix_window or end < groups[-1][1]
            or layout.raw_starts[base['line_index']]+base['raw_char_count'] > offset):
        return None
    path = m._path
    if trailing:
        # One extra ordinary character in a local recovery may be the
        # start of the next clause. It cannot supply the proof itself.
        q = len(m.transcript)
        if (not path or path[-1] != (q-1, q, end, end, False)
                or len(windows[-1][1]) < 2 or not _ordinary(m.raw_transcript[-1:])):
            return None
        path = path[:-1]
    raw = ''.join(layout.display_lines)
    voiced = ''.join(d for _, d in windows)
    if not m.raw_transcript.endswith(voiced):
        return None
    # A split number may have rewritten the normalized buffer. Use the
    # original spelling for identity only. Authorization still comes
    # exclusively from fresh voiced text in this evidence epoch.
    heard = m.raw_transcript[-128:]
    if trailing:
        heard = heard[:-1]
        voiced = voiced[:-1]
    tokens = list(_NUMERIC_TOKEN.finditer(heard))[-len(groups):]
    if len(tokens) != len(groups):
        return None
    start = tokens[0].start()
    if (len(heard)-start <= len(windows[-1][1])-int(trailing)
            or not _ordinary(heard[start-1:start])):
        return None
    spoken = normalize_alignment(heard[start:])
    qend = len(m.transcript)-int(trailing)
    q = qend-len(spoken)
    if (q < m._evidence_floor or m.transcript[q:qend] != spoken
            or not _prefix_supported(m, min(held, first), first, q, True)):
        return None
    # If the canonical cursor already entered a digit group, require an
    # adjacent anchor as well as the original unpainted raw boundary.
    if held > first and (first < 3 or q-3 < m._evidence_floor
                         or m.transcript[q-3:q] != m.script[first-3:first]):
        return None
    # A native recovery can start after *all* counts in a run. This case
    # can withhold colour on an already committed advance, never grant it.
    # Require all raw words and quantities in consecutive voiced windows,
    # a literal anchor, and an exact suffix path after the final counter.
    detached = (not conflicts and len(groups) >= 2 and held == first and path
                and path[0][2] in (groups[-1][1], groups[-1][1]+1))
    if detached:
        anchor = m.script[max(0, first-4):first]
        if (len(anchor) != 4 or not _ordinary(anchor) or q-4 < m._evidence_floor
                or m.transcript[q-4:q] != anchor or not heard[:start].endswith(anchor)
                or not voiced.endswith(heard[start:]) or end-groups[-1][1] < minimum
                or m.script.find(m.script[first-4:end]) != m.script.rfind(m.script[first-4:end])):
            return None
    exact = {(a, c) for a, b, c, d, ok in path if ok and b-a == d-c == 1}
    masks, pairs = [], set()
    last_right, last_token = right, tokens[0]
    for i, ((left, stop, r0, r1, value), token) in enumerate(zip(groups, tokens)):
        prefix = heard[:token.end()]
        if token.start() and heard[token.start()-1] == '第' and raw[r0-1:r0] == '第':
            prefix = token.group()
        heard_value = _heard_integer(prefix)
        unit = raw[r1:r1+1]
        if (not heard_value or unit not in _COUNTERS or layout.raw_row_for(r0) != layout.raw_row_for(r1-1)
                or _CONTEXT.search(raw[:r0]) and raw[r0-1:r0] != '第'
                or not _INTEGER.fullmatch(value) or m.transcript[q:q+len(heard_value)] != heard_value):
            return None
        q1 = q + len(heard_value)
        outside = detached or (i == 0 and (heard_value, value) not in conflicts)
        if value == heard_value:
            if not detached and any((q+j, left+j) not in exact for j in range(stop-left)):
                return None
        else:
            if (raw[r0:r1] != value or _CONTEXT.search(raw[:r0])
                    or r0 and raw[r0-1] not in _SEPARATORS and not _ordinary(raw[r0-1])
                    or (not outside and (heard_value, value) not in conflicts)):
                return None
            # A local match may begin on or just beyond the counter
            # when the disputed values do not even share one digit.
            if outside and not detached:
                anchor = m.script[max(0, left-4):left]
                if (not path or path[0][2] not in (stop, stop+1) or len(anchor) != 4
                        or not _ordinary(anchor) or q-4 < m._evidence_floor
                        or m.transcript[q-4:q] != anchor):
                    return None
            elif not detached and not any((u, t) in exact for u in range(q, q1) for t in range(left, stop)):
                return None
            row = layout.raw_row_for(r0)
            masks.append(dict(line_index=row, start=r0-layout.raw_starts[row], end=r1-layout.raw_starts[row]))
            if not outside:
                pairs.add((heard_value, value))
            last_right, last_token = stop, token
        if stop == end:
            # A second, exact count can close the native five-character
            # suffix. It cannot be a disputed or partially matched token.
            if conflicts or value != heard_value or token.end() != len(heard):
                return None
            q = q1
            break
        nxt = groups[i+1][0] if i+1 < len(groups) else end
        raw_end = groups[i+1][2] if i+1 < len(groups) else _frontier(layout, end)
        fragment = m.script[stop:nxt]
        words = heard[token.end():tokens[i+1].start() if i+1 < len(tokens) else None]
        skip = int(outside and value != heard_value and path[0][2] == stop+1)
        if detached:
            skip = min(len(fragment), max(0, path[0][2]-stop))
        if (not _ordinary(fragment) or fragment != words or
                ''.join(ch for ch in raw[r1:raw_end] if ch not in _SEPARATORS) != words
                or any((q1+j, stop+j) not in exact for j in range(skip, len(fragment)))):
            return None
        q = q1 + len(fragment)
    tail = m.script[last_right:end]
    # Require at least two distinct voiced windows *after* the last
    # disputed quantity, including the actual source of the final glyph.
    owners = {_native(token, 'window') for lo, hi, token in m._source_event_spans
              if hi > qend-len(tail) and lo < qend}
    # A previous silent/ambiguous interval cannot donate witnesses.
    # A fresh, unique ordinary suffix can reconnect the exact path.
    available = {w[0] for w in windows}
    if not owners.issubset(available):
        if (len(voiced) < 6 or not _ordinary(voiced) or not tail.endswith(voiced)
                or m.script.find(voiced) != m.script.rfind(voiced)):
            return None
        owners = {_native(token, 'window') for lo, hi, token in m._source_event_spans
                  if hi > qend-len(voiced) and lo < qend}
    if (not masks or q != qend or set(conflicts) != pairs or len(tail) < minimum
            or len(heard)-last_token.end() <= len(windows[-1][1])-int(trailing)
            or len(owners) < 2 or windows[-1][0] not in owners
            or not owners.issubset(available)
            or m.script.find(tail) != m.script.rfind(tail)
            or not path or (path[-1][1], path[-1][3]) != (qend, end)):
        return None
    return masks


def _substituted_count(m, left, right, end):
    """Return a literal Han replacement and its exact suffix, never a spoken number."""
    # Only a literal, unique continuation starting at the counter will do.
    tail = m.script[right:end]
    if (not _ordinary(tail) or m.script.find(tail) != m.script.rfind(tail)
            or not m.raw_transcript.endswith(tail) or not m.transcript.endswith(tail)):
        return None
    q = len(m.transcript)-len(tail)
    if m._path[-len(tail):] != [(q+i, q+i+1, right+i, right+i+1, True)
                                for i in range(len(tail))]:
        return None
    # Use both literal sides of the gap. No omissions, digits, identifiers,
    # punctuation or folded equivalents inside the substituted word.
    anchor = m.script[max(0, left-4):left]
    before = m.raw_transcript[:-len(tail)]
    if len(anchor) != 4 or not _ordinary(anchor):
        return None
    at = before.rfind(anchor, max(0, len(before)-8))
    if at < 0:
        return None
    gap = before[at+len(anchor):]
    if (not _ordinary(gap) or q-len(anchor+gap) < m._evidence_floor
            or not m.transcript[:q].endswith(anchor+gap)
            or anchor+gap+tail in m.script):
        return None
    return gap+tail


def _word_for_count(view, previous, end, windows):
    """Withhold a count crossed by a native commit after a Han substitution.

    This is negative evidence only. Do not interpret homophones as numbers,
    and never authorize a new cursor, turn, or transcript edit here.
    """
    if not previous or len(windows) < 2 or end-previous['cursor'] < 5:
        return None
    span = _span(view, previous['cursor'], end, 4)
    if not span:
        return None
    left, right, _, mask = span
    m, layout = view.inner, view.layout
    raw_position = layout.raw_starts[previous['line_index']] + previous['raw_char_count']
    if raw_position > layout.raw_starts[mask['line_index']] + mask['start']:
        return None
    proof = _substituted_count(m, left, right, end)
    if not proof:
        return None
    first = len(m.transcript)-len(proof)
    # Reconstruct ownership of the replacement and the whole suffix.
    # No stale, low-volume or pre-seek observation can supply either.
    expected = []
    for owner, delta in reversed(windows):
        n = min(len(delta), len(proof)-len(expected))
        stop = len(proof)-len(expected)
        if delta[-n:] != proof[stop-n:stop]:
            return None
        expected[:0] = [owner]*n
        if len(expected) == len(proof):
            break
    if len(expected) != len(proof) or len(set(expected)) < 2:
        return None
    owners = []
    for lo, hi, token in m._source_event_spans:
        owners.extend([_native(token, 'window')]*max(0, hi-max(lo, first)))
    return mask if owners == expected else None


class NumericPaint:
    def __init__(self, enabled, *, extended=True, word_guard=True):
        self.word_guard = bool(enabled and word_guard)
        self.word_count = 0
        self.extended = extended
        self.enabled = enabled
        self.failure = self.last = self.epoch = self.visible = None
        self.previous = self.run_origin = None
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
                or not (end == matched.cursor == matched.candidate_end == m.cursor)):
            return
        projecting = base['source'] == 'hold'
        primary = matched.recovery_mode == 'exact' and matched.recovery_reason == 'exact_primary'
        if (self.word_guard and not self.visible and not matched.numeric_conflicts
                and matched.recovery_mode == 'exact' and base['source'] == 'committed'
                and base['fresh'] and base['advanced'] and base['cursor'] == end
                and len(self.excluded) < _MAX_GAPS):
            mask = _word_for_count(view, self.previous, end, self.windows)
            if mask and (not self.excluded or
                         (mask['line_index'], mask['start']) >=
                         (self.excluded[-1]['line_index'], self.excluded[-1]['end'])):
                self._apply(packet, view, base, end, mask, False)
                self.word_count += 1
                self.last['reason'] = 'word_in_count_slot'
                return
        if self.extended and self._series(packet, view, matched, end, projecting, primary):
            return
        if not primary:
            return
        if projecting:
            if (not cue['trusted_match'] or len(matched.numeric_conflicts) != 1
                    or end <= (self.visible or base)['cursor']):
                return
            held, conflict, minimum = base['cursor'], matched.numeric_conflicts[0], 6
        else:
            held, conflict, minimum = self.previous['cursor'] if self.previous else None, None, 5
            if (self.visible or held is None or matched.numeric_conflicts
                    or base['source'] != 'committed' or base['cursor'] != end
                    or not base['fresh'] or not base['advanced']
                    or not m.script[held:held+1].isdigit()):
                return
        candidate = _span(view, held, end, minimum)
        retry = bool(not candidate and self.extended and projecting
                     and (self.visible or self.run_origin) and self.excluded)
        if retry:
            # The earliest conflict can fall outside the aligner's sliding
            # window while a later one is still active. Revalidate the
            # most recent already excluded count, never skip a new one.
            last = self.excluded[-1]
            raw = view.layout.raw_starts[last['line_index']] + last['start']
            held = view.layout.canonical_at_raw(raw)
            candidate = _span(view, held, end, minimum)
        if not candidate:
            return
        mask = candidate[-1]
        if self.visible or retry:
            if self.excluded[-1] != mask:
                return
        elif len(self.excluded) >= _MAX_GAPS or (self.excluded and
                (mask['line_index'], mask['start']) < (self.excluded[-1]['line_index'], self.excluded[-1]['end'])):
            return
        if not _exact_tail(view, held, candidate, end, conflict, self.windows, minimum, self.extended):
            return
        self._apply(packet, view, base, end, mask, projecting)

    def _series(self, packet, view, matched, end, projecting, primary):
        base = packet['reading_progress']
        if projecting:
            if (not packet['controller']['trusted_match'] or not matched.numeric_conflicts
                    or end <= (self.visible or base)['cursor']
                    or not (primary or self.visible and matched.recovery_reason == 'local_recovery')):
                return False
            origin = base
        else:
            origin = self.previous
            if (self.visible or not origin or end-origin['cursor'] < 7 or matched.numeric_conflicts
                    or base['source'] != 'committed' or base['cursor'] != end
                    or not base['fresh'] or not base['advanced'] or matched.recovery_mode != 'exact'):
                return False
        masks = _count_run(view, origin, end, matched.numeric_conflicts, self.windows,
                           trailing=projecting and not primary)
        if (not masks and projecting and self.run_origin and self.excluded):
            again = _count_run(view, self.run_origin, end, matched.numeric_conflicts,
                               self.windows, trailing=not primary)
            if again and all(mask in self.excluded for mask in again):
                masks = again
        if not masks:
            return False
        known = [x for x in self.excluded if x in masks]
        new = masks[len(known):]
        if (masks[:len(known)] != known or len(self.excluded)+len(new) > _MAX_GAPS
                or self.visible and self.excluded[-1] not in known):
            return False
        if new and self.excluded:
            prev = self.excluded[-1]
            if (new[0]['line_index'], new[0]['start']) < (prev['line_index'], prev['end']):
                return False
        self.excluded.extend(new)
        self._apply(packet, view, base, end, masks[-1], projecting)
        if not projecting:
            self.run_origin = origin
        return True

    def _apply(self, packet, view, base, end, mask, projecting):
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
            self.visible = self.last_window = self.previous = self.run_origin = None
            self.windows.clear()
            self.excluded.clear()
        # A previously withheld count may re-enter the matcher window
        # after an ordinary boundary commit. Re-prove it from the same
        # voiced sequence, never from an older epoch or a stale location.
        if self.run_origin and base['cursor']-self.run_origin['cursor'] > view.suffix_window:
            self.run_origin = None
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
        self.previous = self.visible or base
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
            enabled=True, extended=self.extended, applied_count=self.count, unconfirmed_count=len(self.excluded),
            word_guard=self.word_guard, word_exclusions=self.word_count,
            last_application=self.last, failure=self.failure)
