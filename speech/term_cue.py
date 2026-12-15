"""One-row handoff after a lexical identity phrase and an independently read acronym."""
import re

from speech.display_alignment_v0439 import _native
from speech.lexical_paint import _ordinary
from speech.numeric_paint import _CONTEXT, _SEPARATORS
from speech.term_paint import _term


def qualify(controller, proof, line, pos):
    """Validate actual committed text. No painted state or synthetic evidence."""
    previous, controller._term_prefix = controller._term_prefix, None
    b = controller._resume_owner()
    if (not b or b.controller is not controller or b.mode != 'forward' or b._following_local
            or b._epoch_rebased or b._event_requires_context_reset or b._presentation_failure
            or b.last_input_evidence_source != 'committed_aligned_support'
            or proof is not b.last_row_evidence or proof['row_index'] != line
            or proof['reading_cursor'] != pos or proof['numeric_conflicts'] or proof['ambiguous']
            or not b.last_presentation or b.last_presentation['action'] != 'base'
            or b.last_presentation['visible_index'] != line
            or b.last_reading_progress['source'] != 'committed' or b.last_reading_progress['reset']
            or b.last_reading_progress['cursor'] != pos or not b.last_reading_progress['fresh']):
        return False
    m, ledger = b.matcher, b.presentation_projection.ledger
    start, end = m.starts[line], m.ends[line]
    event = ledger._offer
    if (not ledger.active or not event or event['bridge'] is not b or event['matcher'] is not m
            or not controller.speech_on_rms <= event['rms'] <= 1 or line+1 >= len(m.ends)
            or not end+4 <= pos < m.ends[line+1] or controller.last_trusted_cursor != end-4
            or not 5 <= end-start <= 8 or end < 8):
        return False
    result = event['matched']
    if (not result or not result.advanced or result.candidate_rejection or result.numeric_conflicts
            or result.candidate_line_index != line+1 or result.candidate_start != end
            or ledger._ambiguous(result) or result.delta_mode != 'delta'
            or not (pos == result.candidate_end == result.cursor == m.cursor == b.reading_cursor)):
        return False

    # The previous row must end in a complete lexical identity, never an
    # ordinary count. This restricts scope; it contributes no trusted letters.
    current = m.display_lines[line].rstrip(_SEPARATORS)
    following = m.display_lines[line+1].rstrip(_SEPARATORS)
    length = pos-end
    q = len(m.transcript)-length
    heard = m.raw_transcript[-(length+8):]
    if (q-8 < m._evidence_floor or len(heard) != length+8 or len(current) != end-start
            or not following or not _ordinary(current[:-4])
            or not set(range(start, end-4)) <= set(proof['support_positions'])
            or _term(m.script[end-8:end-4]+current[-4:]+following[0], heard[:9]) != ('identity', 8)):
        return False

    # Only an uninterrupted, complete alphabetic initialism between Han
    # words. Require all of its letters and a fresh literal beyond it.
    parts = re.fullmatch(r'([一-鿿]+)([A-Z]{2,5})([一-鿿]+)', following)
    if not parts or not _ordinary(parts[1]+parts[3]) or _CONTEXT.search(parts[1]):
        return False
    prefix = parts.end(2)
    owner = event['native_id']
    if length < prefix:
        # A partial initialism can only be remembered, never turn a row.
        if (parts.start(2) < length and proof['next_support_chars'] == length
                and pos-1 in proof['fresh_target_positions'] and result.confidence == 1):
            controller._term_prefix = (owner, line, pos, proof['epoch'])
        return False
    split = event['query_span'][0]-q
    if (not 6 <= prefix <= length-2 or result.evidence_chars < 7 or not parts.start(2) < split < prefix
            or previous != ((*owner[:2], owner[2]-3, 'window'), line, end+split, proof['epoch'])
            or b.last_presentation['cursor'] != end+split
            or m.script.find(following[:prefix].lower()) != m.script.rfind(following[:prefix].lower())
            or proof['next_support_chars'] < prefix or pos-1 not in proof['fresh_target_positions']):
        return False
    query = heard[8:]
    if (not query[parts.start(2):prefix].isascii() or query[:prefix].lower() != following[:prefix].lower()
            or query[-1] != following[length-1] or not _ordinary(query[prefix:])
            or query.lower() != m.transcript[q:] or following[:length].lower() != m.script[end:pos]):
        return False
    # An arbitrary mismatch here can reverse the meaning (需要 / 不要,
    # 入库 / 出库). Limit the directional exception to a complete technical
    # word, with the rest of the observed text matching literally.
    tail = following[prefix:length]
    spoken = query[prefix:]
    if spoken != tail and not (tail.startswith('物料') and spoken == '无料'+tail[2:]):
        return False
    expected = [(q+i, q+i+1, end+i, end+i+1, a == z)
                for i, (a, z) in enumerate(zip(query.lower(), m.script[end:pos]))]
    if m._path[-length:] != expected:
        return False
    # A single continuous run across the identity and both sides of the
    # initialism. Silence, endpoint, rebase or seek invalidates the run.
    spans = [(lo, hi, _native(owner, 'window')) for lo, hi, owner in m._source_event_spans if hi > q-4]
    recent = b.row_evidence_tracker._query_events[-len(spans):]
    return (len(spans) >= 4 and all(owner for _, _, owner in spans)
            and [(lo, hi) for lo, hi, _ in spans] == [(e['start'], e['end']) for e in recent]
            and spans[0][0] <= q-4 and spans[-1] == (q+split, q+length, event['native_id'])
            and all(b1 == a2 and y == (*x[:2], x[2]+3, 'window')
                    for (_, b1, x), (a2, _, y) in zip(spans, spans[1:])))
