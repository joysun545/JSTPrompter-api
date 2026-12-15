"""Display-only recovery after a strongly anchored gap at a clause boundary.

The cue must already have moved. Never guess a trailing character or move
the matcher. Reuse the term painter's epoch, catch-up and output handling.
"""
from speech.display_alignment_v0439 import _native
from speech.lexical_paint import _ordinary
from speech.numeric_paint import _frontier, _SEPARATORS
from speech.presentation_evidence_v0438 import PresentationEvidenceLedger
from speech.protected_spans_v0435 import ProtectionMap
from speech.tail_paint import _identity
from speech.term_paint import TermPaint

_ANCHOR = 6
# Do not extrapolate the leading character of an unknown word, code,
# verb or negation from an echo. Only allow familiar calendar expressions.
_PERIODS = frozenset('年初 年中 年末 年底 月初 月中 月末 月底 季初 季末 季底 周初 周中 周末'.split())
# A bare final 时 can be part of a unit (小时) or a lexical word (超时).
# Allow it only as a conditional ending after a complete state or event.
_CONDITIONS = ('异常', '差异', '变化', '偏差', '故障', '问题', '波动', '中断',
               '冲突', '风险', '失效', '失败', '成功', '完成', '结束', '发生')


def _prove(view, anchor, guide, parts):
    """Require consecutive owners, an unchanged path, and a literal new ending."""
    held, q, owner, line = anchor
    layout, m = view.layout, view.inner
    delta = ''.join(parts)
    prior = m.script[held-_ANCHOR:held]
    start, end = layout.starts[line], layout.ends[line]
    row = layout.display_lines[line].rstrip(_SEPARATORS)
    if (guide != line or not _ordinary(prior) or not _ordinary(row)
            or row != m.script[start:end] or end-start < 5
            or q-_ANCHOR < m._evidence_floor or len(m.transcript) != q+len(delta)
            or not m.raw_transcript.endswith(prior+delta)
            or not m.transcript.endswith(prior+delta)
            or m._path[-_ANCHOR:] != [(q+i, q+i+1, held+i, held+i+1, True)
                                      for i in range(-_ANCHOR, 0)]):
        return None
    if held+1 == start and len(parts) == 2:
        # A weak final grammatical particle was not transcribed. Do not
        # substitute an arbitrary content word, and never cross a soft wrap.
        if (m.script[held] != '时' or not prior.endswith(_CONDITIONS)
                or len(delta) < 3 or not row.startswith(delta)):
            return None
        kind, suffix = 'clause_particle', delta
    elif held == start and len(parts) == 3:
        # Repeated preceding syllable and doubled onset, followed by a
        # distinct voiced continuation. No unrelated insertion is allowed.
        suffix = delta[2:]
        if (len(parts[1]) < 3 or len(parts[2]) < 2 or len(suffix) < 3
                or delta[:2] != prior[-1]+row[1] or not row[1:].startswith(suffix)
                or row[:2] not in _PERIODS or row[0] == prior[-1]):
            return None
        kind = 'boundary_echo'
    else:
        return None
    stop = held+1+len(suffix)
    if (stop >= end or len(set(suffix)) < 3
            or m.script.find(suffix) != m.script.rfind(suffix)
            or m.script.find(prior) != m.script.rfind(prior)
            or prior+delta in m.script):
        return None
    # The preceding punctuation must be a real clause boundary. Check
    # protected spans on the unbroken semantic text (not the display row).
    semantic = layout.semantic_row_for(start)
    if (not semantic or start != layout.semantic_starts[semantic]
            or layout.semantic_maps[semantic-1].raw[-1] not in _SEPARATORS):
        return None
    for pos in {semantic, layout.semantic_row_for(held)}:
        base = layout.semantic_starts[pos]
        if ProtectionMap(layout.semantic_maps[pos].raw).positions.intersection(range(held-base, stop-base)):
            return None
    expected = [owner, owner]
    for i, part in enumerate(parts, 1):
        expected.extend([(*owner[:2], owner[2]+3*i, 'window')]*len(part))
    owners = []
    for lo, hi, source in m._source_event_spans:
        owners.extend([_native(source, 'window')]*max(0, hi-max(q-2, lo)))
    if owners != expected:
        return None
    offset = _frontier(layout, stop)
    if layout.raw_row_for(offset) != line or offset-layout.raw_starts[line] != stop-start:
        return None
    return kind, dict(cursor=stop, line_index=line, raw_char_count=stop-start,
                      raw_line_length=len(layout.display_lines[line]))


class ContinuationPaint(TermPaint):
    diagnostic_key = 'continuation_paint'

    def _advance(self, packet, view, matched, voice_rms):
        base, frame = packet['reading_progress'], packet['presentation']
        cue, follow = packet['controller'], packet['follow_recovery']
        if (self.visible or base['reset'] or packet['final'] or packet['endpoint'] or frame['reset']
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
        previous, self.anchor = self.anchor, None
        event, m = packet['asr_events'][0], view.inner
        owner, delta = _identity(packet, event), event['asr_delta']
        if (not owner or owner[3] != 'window' or len(packet['asr_events']) != 1
                or event['capture_time_sec'] != packet['capture_time_sec']
                or not voice_rms <= event['window_rms'] <= 1
                or m.raw_transcript != event['transcript'] or m.transcript != event['alignment_transcript']
                or not (m.cursor == packet['reading_cursor'] == base['cursor'])):
            return
        line = frame['visible_index']
        if delta and (not _ordinary(delta) or len(delta) > 5 or m.last_event_mode != 'delta'
                      or m.last_event_fresh_chars != len(delta) or matched is None
                      or matched.numeric_conflicts or PresentationEvidenceLedger._ambiguous(matched)):
            return
        if base['source'] != 'hold':
            if (delta and base['source'] == 'committed' and base['advanced'] and base['fresh']
                    and m.cursor >= _ANCHOR and line > 0 and view.layout.starts[line]-m.cursor in (0, 1)
                    and cue['trusted_match'] and cue['fresh_match'] and packet['reading_advanced']
                    and matched.advanced and matched.recovery_mode == 'exact'
                    and not matched.candidate_rejection and follow['evidence_source'] == 'committed_aligned_support'):
                self.anchor = m.cursor, len(m.transcript), owner, line
                self.deltas = []
            return
        if not previous or packet['reading_advanced'] or line != previous[-1] or previous[0] != m.cursor:
            return
        source = previous[2]
        if owner != (*source[:2], source[2]+3*(len(self.deltas)+1), 'window'):
            return
        if not self.deltas:
            # Only a voiced, empty window can separate anchor and recovery.
            if not delta and matched is None:
                self.deltas.append('')
                self.anchor = previous
            return
        if (not delta or matched.advanced or matched.candidate_rejection != 'no_row_local_suffix_match'
                or matched.recovery_reason != 'no_safe_row_local_recovery'):
            return
        self.deltas.append(delta)
        if len(self.deltas) == 2 and m.cursor == view.layout.starts[line]:
            self.anchor = previous
            return
        proof = _prove(view, previous, line, self.deltas)
        if proof:
            kind, point = proof
            self.visible = dict(point, epoch=base['epoch'], source='committed', fresh=True, advanced=True)
            self.count += 1
            self.last = dict(seq=packet['seq'], kind=kind, base_cursor=base['cursor'], cursor=point['cursor'])
