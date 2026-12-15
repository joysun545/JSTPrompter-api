"""Anchored, display-only feedback for a complete spoken technical term.

Never feed spelling variants into the ASR transcript, matcher, guide, or
quantity rules. Require an exact committed left context, native voiced
windows, the whole term and a new literal character after it.
"""
from speech.alignment_v0411 import normalize_alignment
from speech.display_alignment_v0439 import _native
from speech.lexical_paint import _ordinary
from speech.numeric_paint import _frontier, _SEPARATORS, _CONTEXT
from speech.tail_paint import _identity
from speech.presentation_evidence_v0438 import PresentationEvidenceLedger

# Whole technical terms only. A variant cannot match in the reverse direction
# or as a syllable in another word. Keep plausible alternatives directional.
_VARIANTS = {
    '召回': ('召毁', '招回'), '追溯': ('追速', '追塑', '追诉'),
    '设备激活': ('设备集火', '设备集合', '设备激火'),
    '维修服务': ('微修服务',), '售后服务': ('受后服务', '售候服务'),
    '物料清单': ('勿料清单', '误料清单'),
}
# The 一 in a complete identity term is lexical. Never accept an alternative
# quantity, a digit spelling or a partial identity phrase in this branch.
_IDENTITY = frozenset('一机一码 一物一码 一品一码 一车一码 一箱一码 一件一码 一企一档 一机一档 一车一档'.split())
_YI = frozenset('一宜已衣依移义译乙易以')
_ANCHOR = 4


def _term(raw, observed):
    offsets = [i for i, char in enumerate(raw) if char not in _SEPARATORS]
    target = ''.join(raw[i] for i in offsets)
    if (len(target) != len(observed) or target == observed
            or target[:_ANCHOR] != observed[:_ANCHOR]):
        return None
    # A short part of the word may already belong to the committed anchor.
    for word in (*_IDENTITY, *_VARIANTS):
        start = target.find(word)
        end = start + len(word)
        if (not 0 < start <= _ANCHOR+2 or not _ANCHOR < end < len(target)
                or not raw.startswith(word, offsets[start]) or not _ordinary(target[:start])
                or _CONTEXT.search(target[:start]) or not _ordinary(target[end:])
                or target[:start] != observed[:start] or target[end:] != observed[end:]):
            continue
        heard = observed[start:end]
        if word in _IDENTITY:
            if heard[1::2] == word[1::2] and all(c in _YI for c in heard[::2]):
                return 'identity', end
        elif heard in _VARIANTS[word]:
            # 集合 is itself a valid noun. Require an explicit activation field.
            if heard == '设备集合' and not target[end:].startswith(('数量', '状态', '时间', '日期', '记录')):
                continue
            return 'term', end
    return None


def _boundary_tail(view, anchor, guide):
    """The ASR kept a surplus syllable just before an already visible row.

    Its predecessor must be a literal match owned by that same voiced
    window. This test alone never authorizes paint.
    """
    held, q, _ = anchor
    return (0 < guide < len(view.layout.ends) and view.layout.starts[guide] == held+1
            and view.inner._path[-1:] == [(q-1, q, held, held, False)])


def _prove(view, anchor, deltas, guide, *, extended=False):
    m, layout = view.inner, view.layout
    held, q, owner = anchor
    boundary = extended and _boundary_tail(view, anchor, guide)
    # Reconsider exactly one inserted Han character. Its owner stays
    # attached to it. An empty window is not a character or a witness.
    if '' in deltas and not boundary:
        return None
    observed = ''.join(deltas)
    if boundary:
        if not 2 <= len(observed) <= 6 or not _ordinary(observed):
            return None
        q -= 1
        observed = m.transcript[q:q+1] + observed
    end = held + len(observed)
    left, start = held-_ANCHOR, q-_ANCHOR
    if (held != m.cursor or start < m._evidence_floor or end > layout.total_chars
            or len(observed) > 10 or len(m.transcript) != q+len(observed)
            or not m.raw_transcript.endswith(observed)):
        return None
    # Check the same four exact operations just before the frozen cursor.
    path = m._path[:-1] if boundary else m._path
    if path[-_ANCHOR:] != [(start+i, start+i+1, left+i, left+i+1, True)
                             for i in range(_ANCHOR)]:
        return None
    raw = ''.join(layout.display_lines)[_frontier(layout, left):_frontier(layout, end)]
    heard = m.raw_transcript[-(_ANCHOR+len(observed)):]
    term = _term(raw, heard)
    if not term:
        return None
    if boundary and (term != ('term', _ANCHOR+1) or end > layout.ends[guide]
                     or end >= layout.total_chars):
        return None
    key = m.script[left:end]
    alternate = normalize_alignment(heard)
    if (normalize_alignment(raw) != key or alternate != m.transcript[start:]
            or m.script.find(key) != m.script.rfind(key) or alternate in m.script):
        return None
    # No reuse of observations across a seek, pause, normalization rewrite,
    # duplicate packet or skipped window. Every owner must still be present.
    owners = []
    for low, high, source in m._source_event_spans:
        owners.extend([_native(source, 'window')] * max(0, high-max(low, q-1)))
    expected = [owner, owner] if boundary else [owner]
    for i, part in enumerate(deltas, 1):
        expected.extend([(*owner[:2], owner[2]+3*i, 'window')] * len(part))
    if owners != expected:
        return None
    kind, term_end = term
    if boundary:
        kind = 'term_after_empty_window' if '' in deltas else 'term_boundary'
    # The guide remains authoritative. Leave final-glyph handling to the
    # normal terminal path and require two windows for numeral-like terms.
    stop = min(end, layout.ends[guide], layout.total_chars-1)
    if stop < left+term_end or (kind == 'identity' and len(deltas) < 2):
        return None
    offset = _frontier(layout, stop)
    line = layout.raw_row_for(offset)
    return kind, dict(cursor=stop, line_index=line, raw_char_count=offset-layout.raw_starts[line],
                      raw_line_length=len(layout.display_lines[line]))


class TermPaint:
    diagnostic_key = 'term_paint'

    def __init__(self, enabled, *, extended=True):
        self.extended = extended
        self.enabled = enabled
        self.visible = self.anchor = self.last = self.failure = None
        self.deltas = []
        self.count = 0

    def _advance(self, packet, view, matched, voice_rms):
        base, frame = packet['reading_progress'], packet['presentation']
        cue, follow = packet['controller'], packet['follow_recovery']
        if (base['reset'] or packet['final'] or packet['endpoint'] or frame['reset']
                or frame['action'] != 'base' or frame.get('failure')
                or frame['cursor'] != base['cursor'] or frame['epoch'] != base['epoch']
                or follow['mode'] != 'forward' or follow['following_local']
                or follow['atomic_quantity_gate'] or follow['atomic_display_span']
                or follow['tail_paint']['pending'] or not cue.get('speech_active')
                or cue['pause_transition'] or cue['resume_guard'] or cue['recovery_status'] != 'normal'):
            self.anchor = None
            return
        if not packet['asr_events']:
            return
        event, m = packet['asr_events'][0], view.inner
        owner, delta = _identity(packet, event), event['asr_delta']
        if (not owner or owner[3] != 'window' or len(packet['asr_events']) != 1
                or event['capture_time_sec'] != packet['capture_time_sec']
                or m.raw_transcript != event['transcript'] or m.transcript != event['alignment_transcript']
                or not (m.cursor == packet['reading_cursor'] == base['cursor'])):
            self.anchor = None
            return
        if not delta:
            # Keep only a complete row-final candidate across one real
            # empty window in the same speech segment. Grant nothing yet.
            if (self.extended and self.anchor and not self.deltas and matched is None
                    and base['source'] == 'hold' and not packet['reading_advanced']
                    and _boundary_tail(view, self.anchor, frame['visible_index'])
                    and owner == (*self.anchor[-1][:2], self.anchor[-1][2]+3, 'window')):
                self.deltas.append('')
            else:
                self.anchor = None
            return
        if (not voice_rms <= event['window_rms'] <= 1
                or m.last_event_mode != 'delta' or m.last_event_fresh_chars != len(delta)
                or matched is None or matched.numeric_conflicts):
            self.anchor = None
            return
        if base['source'] != 'hold':
            self.anchor = None
            if (base['source'] == 'committed' and base['advanced'] and base['fresh']
                    and matched.advanced and packet['reading_advanced'] and m.cursor >= _ANCHOR
                    and cue['fresh_match'] and cue['trusted_match'] and not matched.candidate_rejection
                    and follow['evidence_source'] == 'committed_aligned_support'):
                self.anchor = m.cursor, len(m.transcript), owner
                self.deltas = []
            return
        if not self.anchor:
            return
        previous = self.anchor[-1]
        if (len(self.deltas) >= 4 or len(delta) > 10
                or owner != (*previous[:2], previous[2]+3*(len(self.deltas)+1), 'window')):
            self.anchor = None
            return
        if (self.extended and _boundary_tail(view, self.anchor, frame['visible_index'])
                and (PresentationEvidenceLedger._ambiguous(matched)
                     or matched.candidate_rejection not in ('', 'no_row_local_suffix_match'))):
            self.anchor = None
            return
        self.deltas.append(delta)
        proof = _prove(view, self.anchor, self.deltas, frame['visible_index'], extended=self.extended)
        if proof and proof[1]['cursor'] > (self.visible or base)['cursor']:
            kind, point = proof
            self.visible = dict(point, epoch=base['epoch'], source='committed', fresh=True, advanced=True)
            self.count += 1
            self.last = dict(seq=packet['seq'], kind=kind, base_cursor=base['cursor'], cursor=point['cursor'])

    def publish(self, packet, view, matched, voice_rms):
        if not self.enabled:
            return
        base = packet['reading_progress']
        if self.visible:
            if (base['reset'] or self.visible['epoch'] != base['epoch']
                    or base['cursor'] >= self.visible['cursor']):
                self.visible = None
            else:
                self.visible = dict(self.visible, source='hold', fresh=False, advanced=False)
        if not self.failure:
            try:
                self._advance(packet, view, matched, voice_rms)
            except Exception as exc:
                self.anchor = None
                self.failure = type(exc).__name__
        if self.visible:
            # Include all pre-existing number exclusions from this frame.
            paint = {**base, **self.visible}
            packet['reading_progress'] = paint
            packet['presentation']['cursor'] = paint['cursor']
            packet['follow_recovery']['reading_progress'] = dict(paint)
            for event in packet['asr_events']:
                if 'follow_input' in event:
                    event['follow_input']['reading_progress'] = dict(paint)
        packet['follow_recovery'][self.diagnostic_key] = dict(
            enabled=True, extended=self.extended, applied_count=self.count,
            last_application=self.last, failure=self.failure)
