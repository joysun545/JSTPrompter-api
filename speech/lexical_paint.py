"""P3: resolve one lexical 零 collision on the outgoing paint frame only.

Keep the numeric path, controller, recovery proofs and internal paint tracker
intact. A session may hold a newer visible color until ordinary paint catches
up. A new reading epoch always wins, including a genuine backward reread.
"""
from __future__ import annotations

import re

from speech.alignment_v0423 import _tokens
from speech.presentation_evidence_v0438 import _native
from speech.reading_progress_v0423 import _NUMERIC_TOKEN


# Require the complete compound in both raw strings. Bare 零售, 零食,
# 零星 and 零件 also start quantity phrases such as 零售后投诉 and 零食品浪费.
_COMPOUND = re.compile(
    r'零部件|零售(?:商|店|网点|渠道|门店|市场|平台|终端|行业|企业|业务|业态|客户|模式|系统|服务)'
    r'|零食(?:店|铺|超市|柜|袋)')
_NUMERIC_CONTEXT = re.compile(
    r'(?:号|码|序列|型号|批次|版本|数量|库存|单价|金额|价格|余额|总计|合计|为|等于|正|负|第)$')
_HAN = re.compile(r'[\u3400-\u9fff]+')
_DIGITS = '一二三四五六七八九'
_WINDOW_PACKETS = 3  # 600 ms of 200 ms packets, same generation only


def _ordinary(raw):
    return bool(_HAN.fullmatch(raw) and not _NUMERIC_TOKEN.search(raw))


def _only_collision(m, q, t):
    # _supported() deduplicates value pairs. Two different 10/0 positions
    # must never look like a single lexical collision. Check the whole path.
    query, target = _tokens(m.transcript), _tokens(m.script)
    conflicts = [(a, b) for a, a1, b, b1, _ in m._path
                 if a1-a == b1-b == 1 and a in query and b in target and query[a] != target[b]]
    return conflicts == [(q, t)] and target[t] == '0'


def _prove(m, layout, anchor, windows, matched, continuing):
    t, start, raw_start, seq = anchor
    end = matched.cursor
    size = end - t
    if not 4 <= size <= m.suffix_window or end > layout.total_chars or len(windows) < 3:
        return None
    # The insertion is its own voiced window. The following word and its
    # exact continuation must come from at least two newer ordinary windows.
    noise = windows[0]
    if (len(noise) not in (1, 2) or noise[-1] not in _DIGITS
            or (len(noise) == 2 and not _ordinary(noise[0]))):
        return None
    q = start + len(noise)
    digit = str(_DIGITS.index(noise[-1])+1)
    if (matched.numeric_conflicts != [(digit+'0', '0')]
            or start < m._evidence_floor+2 or len(m.transcript) != q+size
            or m.raw_transcript[raw_start:] != ''.join(windows)):
        return None
    row = layout.semantic_row_for(t)
    mapping = layout.semantic_maps[row]
    local = t - layout.semantic_starts[row]
    last = layout.semantic_row_for(end-1)
    if local < 2 or not 0 <= last-row <= 2 or (not continuing and last != row):
        return None
    index = mapping.raw_count(local)
    prefix = mapping.raw[:index]
    # The resolver can only start in a single semantic line. A still-visible
    # collision may outlive that line in the matcher's three-line evidence
    # window. Recheck the entire path, allowing only trailing separators.
    parts = []
    for pos in range(row, last+1):
        part = layout.semantic_maps[pos]
        stop = part.raw_count(end-layout.semantic_starts[pos])
        parts.append(part.raw[index if pos == row else 0:stop].rstrip('，。！？、；：.,!?:;'))
    tail = ''.join(parts)
    if (len(prefix) < 2 or not _ordinary(prefix[-2:]) or _NUMERIC_CONTEXT.search(prefix)
            or not _COMPOUND.match(tail) or not _ordinary(tail[1:])
            or tail != ''.join(windows[1:])
            or m.raw_transcript[raw_start-2:raw_start] != prefix[-2:]):
        return None
    # No folds, ambiguous repeated anchor, model or second number.
    key = prefix[-2:] + '0' + tail[1:]
    if (layout.script[t-2:end] != key or layout.script.find(key) != layout.script.rfind(key)
            or m.transcript[start-2:start] != key[:2] or m.transcript[q:] != key[2:]
            or m.transcript[start:q] != noise[:-1]+digit):
        return None
    path = [(start+i, start+i+1, t+i, t+i+1, True) for i in (-2, -1)]
    path += [(i, i+1, t, t, False) for i in range(start, q)]
    path += [(q+i, q+i+1, t+i, t+i+1, True) for i in range(size)]
    if m._path[-len(path):] != path or not _only_collision(m, q, t):
        return None
    # Canonical positions must still belong to the original inference
    # windows, not a later renormalization or a revised transcript.
    owners = {i: _native(owner) for a, b, owner in m._source_event_spans
              for i in range(max(start-1, a), min(q+size, b))}
    expected = [seq]
    for step, text in enumerate(windows, 1):
        expected.extend([(seq[0], seq[1], seq[2]+_WINDOW_PACKETS*step, 'window')] * len(text))
    if [owners.get(i) for i in range(start-1, q+size)] != expected:
        return None
    raw = layout.raw_frontier(last, stop)
    line = layout.raw_row_for(raw)
    return dict(cursor=end, line_index=line, raw_char_count=raw-layout.raw_starts[line],
                raw_line_length=len(layout.display_lines[line]))


class LexicalPaint:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self.failure = self.last = self.visible = self.anchor = None
        self.windows = []
        self.count = 0

    def diagnostics(self):
        return dict(enabled=self.enabled, applied_count=self.count,
                    last_application=self.last, failure=self.failure)

    def _advance(self, packet, view, matched, base, voice_rms):
        cue, recovery = packet['controller'], packet['follow_recovery']
        frame = packet.get('presentation') or {}
        if (packet['final'] or packet['endpoint'] or base['reset'] or not cue.get('speech_active')
                or cue['resume_guard'] or cue['pause_transition'] or cue['recovery_status'] != 'normal'
                or recovery['following_local'] or recovery['mode'] != 'forward'
                or recovery['atomic_quantity_gate'] or recovery['atomic_display_span']
                or frame.get('action') != 'base' or frame.get('failure')
                or frame['epoch'] != base['epoch'] or frame['cursor'] != base['cursor']):
            self.anchor = None
            return
        if not packet['asr_events']:
            return
        event, m = packet['asr_events'][-1], view.inner
        identity = event['event_id']
        native = _native(identity[1:])
        delta = event['asr_delta']
        if (not native or native[2] != packet['seq'] or identity[0] != frame['session_id']
                or native[0] != frame['seek_count'] or event['is_final'] or event['kind'] != 'window'
                or event.get('text_mode', 'delta') != 'delta' or not delta or len(delta) > 12
                or not voice_rms <= event['window_rms'] <= 1 or m.last_event_mode != 'delta'
                or event['transcript'] != m.raw_transcript or event['alignment_transcript'] != m.transcript):
            self.anchor = None
            return
        trusted = (cue['trusted_match'] and cue['fresh_match'] and packet['reading_advanced']
                   and matched is not None and matched.advanced
                   and matched.cursor == matched.candidate_end == m.cursor == packet['reading_cursor']
                   and recovery['evidence_source'] == 'committed_aligned_support')
        if base['source'] != 'hold':
            self.anchor = None
            if (trusted and base['source'] == 'committed' and base['fresh'] and base['advanced']
                    and base['cursor'] == m.cursor and not matched.numeric_conflicts
                    and m.script.startswith('0', m.cursor)):
                self.anchor = (m.cursor, len(m.transcript), len(m.raw_transcript), native)
                self.windows = []
            return
        if not self.anchor:
            return
        start, _, _, previous = self.anchor
        if (start != base['cursor'] or native[:2] != previous[:2] or len(self.windows) > m.suffix_window
                or native[2] != previous[2] + _WINDOW_PACKETS*(len(self.windows)+1)):
            self.anchor = None
            return
        self.windows.append(delta)
        if not packet['reading_advanced']:
            return
        if not trusted or not matched.numeric_conflicts:
            self.anchor = None
            return
        if matched.recovery_reason != 'exact_primary' or matched.recovery_mode != 'exact':
            return
        projected = _prove(m, view.layout, self.anchor, self.windows, matched, self.visible is not None)
        if projected and (not self.visible or m.cursor > self.visible['cursor']):
            self.visible = {**base, **projected, 'source': 'committed', 'advanced': True, 'fresh': True}
            self.count += 1
            self.last = dict(seq=packet['seq'], base_cursor=start, cursor=m.cursor)

    def publish(self, packet, view, matched, voice_rms):
        """Only change wire copies after the complete original transaction."""
        base = packet['reading_progress']
        if self.visible and (base['reset'] or self.visible['epoch'] != base['epoch']
                             or base['cursor'] >= self.visible['cursor']):
            self.visible = None
        if self.visible and self.visible['fresh']:
            self.visible = {**self.visible, 'source': 'hold', 'fresh': False, 'advanced': False}
        if self.enabled and not self.failure:
            try:
                self._advance(packet, view, matched, base, voice_rms)
            except Exception as exc:
                self.anchor = None
                self.failure = type(exc).__name__
        if self.visible:
            packet['reading_progress'] = dict(self.visible)
            packet['presentation']['cursor'] = self.visible['cursor']
            packet['follow_recovery']['reading_progress'] = dict(self.visible)
            for event in packet['asr_events']:
                if 'follow_input' in event:
                    event['follow_input']['reading_progress'] = dict(self.visible)
        packet['follow_recovery']['lexical_paint'] = self.diagnostics()
