"""Phone-only display refinements. The M1.2 controller owns the guide.

An early literal may change the paint frontier but never the recognizer,
the pause state, the next target row, or the spelling of a stored result.
"""
import re
from collections import deque

from speech.mobile_follow import MobileFollow
from speech.lexical_paint import _ordinary
from speech.tail_paint import _identity
from speech.display_alignment_v0439 import _public
from speech.phone_brands import PhoneBrands, MAX_SPANS


# Directed variants are evidence only at the expected, unique location.
# Never replace spelling in the script or the original transcript.
_EDIT_TERMS = {
    '精选金句': ('精选精剧', '精选精句'),
    '提炼金句': ('提炼精剧', '提炼精句'),
    '字幕校对': ('字墨校对', '字母校队'),
    '规划分镜': ('规划分径',),
    '设计分镜': ('设计分径',),
    '语义单元': ('语意单元',),
    '人物构图': ('人物构途',),
}
_RECORDING = re.compile(r'录制一([条段])([两二三四五六七八九])(?:秒钟?|分钟|小时)')


class MobilePrecision(MobileFollow):
    def __init__(self, layout, start_index):
        super().__init__(layout, start_index)
        self.voiced = deque(maxlen=6)
        self.brands = PhoneBrands(layout, self.raw_script)
        self.window_samples = 9600
        self.window_seconds = .6
        self.generation = 0
        self.preview = None
        self.boundary = None
        self.resume_generation = None

    def split_prefix(self, bridge, event, now):
        # The local matcher normally sees the current row and two more.
        # If the last of those rows is split by phone width, allow only a
        # literal continuation of the same already-followed semantic prefix.
        row = bridge.controller.display_line+2
        layout = self.layout
        text = event.get('asr_delta', '')
        if (self.mode != 'forward' or self.gaps or self.after_pause or len(self.voiced) < 2
                or row+1 >= len(layout.starts) or bridge._observer.last_row != row
                or self.guide not in (row, row+1) or not _ordinary(text) or len(text) > 4):
            return None
        owner = _public(event.get('event_id'), bridge.progress_epoch_prefix, 'window')
        previous, _, time = self.voiced[-1]
        if (not owner or owner[:2] != previous[:2] or owner[2] != previous[2]+3
                or abs(now-time-self.window_seconds) > 1e-5 or event.get('capture_time_sec') != now
                or event.get('kind') != 'window' or event.get('is_final') is not False
                or event.get('padding_samples') != 0 or event.get('captured_samples') != self.window_samples
                or event.get('input_samples') != self.window_samples or event.get('text_mode','delta') != 'delta'
                or not .006 <= event.get('window_rms',0) <= 1 or not bridge.controller.speech_active):
            return None
        start = layout.starts[row]
        end = self.cursor+len(text)
        if (not start < self.cursor < end or not layout.ends[row] < end <= layout.ends[row+1]
                or end > bridge.matcher.cursor or not 8 <= end-start <= 12
                or layout.semantic_row_for(start) != layout.semantic_row_for(end-1)
                or layout.semantic_starts[layout.semantic_row_for(start)] != start):
            return None
        prefix = self.script[start:end]
        if (_ordinary(prefix) and self._heard()+text == prefix
                and bridge._observer.raw_transcript+text == prefix
                and event.get('transcript','').endswith(prefix)
                and self.script.find(prefix) == self.script.rfind(prefix)):
            return end
        return None

    @property
    def gap_limit(self):
        return MAX_SPANS - len(self.brands.masks)

    def _terms(self, packet, tail, delta):
        if not packet['follow_recovery']['following_local']:
            if (self.brands.confirm(self, packet) or self.brands.continue_literal(self, packet)
                    or self.brands.joined(self, packet)):
                return True
        return super()._terms(packet, tail, delta)

    def _endpoint(self, packet, before):
        """Remember exactly one row-final Han glyph. Silence cannot spend it."""
        events = packet['asr_events']
        if not events or packet['recognition_pos'] != before + 1:
            return None
        event = events[-1]
        owner = _identity(packet, event)
        if (not owner or owner[3] != 'endpoint' or any(e['asr_delta'] for e in events[:-1])
                or event['asr_delta'] != packet['asr_delta'] or len(event['asr_delta']) != 1):
            return None
        row = self.layout.row_for(before)
        left = self.script[before-3:before+1]
        if (self.layout.ends[row] != before+1 or self.layout.starts[row] > before-3
                or not _ordinary(left) or left[-1] != event['asr_delta']
                or not event['transcript'].endswith(left) or not self.windows
                or not ''.join(v[1] for v in self.windows).endswith(left[:-1])
                or packet['capture_time_sec'] - self.last_time > 1.5
                or sum(level >= .012 and self.last_time-t <= 1.81
                       for t, _, level, _ in self.windows) < 2):
            return None
        return before+1, owner[1]+1, packet['capture_time_sec']

    def _observe(self, packet, blocked, numeric):
        """Collect adjacent, voiced, unpadded windows from this generation."""
        if packet['endpoint'] and packet['asr_events']:
            event = _identity(packet, packet['asr_events'][-1])
            if event and event[3] == 'endpoint' and event[1] == self.generation:
                self.generation += 1
        if blocked or packet['endpoint'] or packet['controller_evidence_suppressed']:
            self.voiced.clear()
            return
        events = packet['asr_events']
        if not events:
            return
        e = events[0]
        owner = _identity(packet, e)
        if (len(events) != 1 or not owner or owner[3] != 'window' or owner[1] != self.generation
                or e['padding_samples']
                or e['captured_samples'] != self.window_samples or e['input_samples'] != self.window_samples
                or not .007 <= e['window_rms'] <= 1 or e['window_rms'] != packet['window_rms']
                or e['capture_time_sec'] != packet['capture_time_sec']
                or e['asr_delta'] != packet['asr_delta'] or not e['transcript'].endswith(e['asr_delta'])
                or not packet['controller']['speech_active']):
            self.voiced.clear()
            return
        # Exact brand spelling can span one live, textless inference or
        # end on a weaker consonant. Neither may support early Chinese paint.
        if numeric or not e['asr_delta'] or e['window_rms'] < .012:
            self.voiced.clear()
            return e
        if self.voiced:
            old, _, time = self.voiced[-1]
            if (owner[:2] != old[:2] or owner[2] != old[2]+3
                    or abs(e['capture_time_sec']-time-self.window_seconds) > 1e-5):
                self.voiced.clear()
        self.voiced.append((owner, e['asr_delta'][-32:], e['capture_time_sec']))
        return e

    def _heard(self):
        return ''.join(w[1] for w in self.voiced)

    def _opening(self, packet, owner, delta):
        """Keep the intro partial. Numeric and classifier paint stays upstream."""
        if (self.start or self.guide or owner[:2] != (0, 0) or packet['recognition_pos']
                or packet['presentation']['seek_count'] or self.after_pause):
            return None
        text = packet['asr_events'][0]['transcript']
        line = self.layout.display_lines[0]
        if text == delta and _ordinary(delta) and len(delta) <= 5:
            n = 0
            while n < len(delta) and line[n:n+1] == delta[n]:
                n += 1
            if (n >= 2 and n < self.layout.ends[0] and self.script.startswith(delta[:n])
                    and self.script.rfind(delta[:n]) == 0):
                return n, 'opening_literal'
        # A near-sounding verb alone is ambiguous ("独自" is a real word).
        # Require two live windows and the exact following quantity context.
        intro = _RECORDING.match(line)
        if (intro and len(self.voiced) == 2 and text == self._heard() and '独自' not in self.script
                and self.script.rfind('录制1'+intro[1]) == 0
                and text.startswith('独自一') and len(text) == 5 and text[4] == intro[2]
                and (text[3] == intro[1] or (intro[1] == '条' and text[3] == '挑'))):
            return 2, 'opening_context'
        return None

    def _editing(self, packet, delta, at):
        if not _ordinary(delta) or not 1 <= len(delta) <= 4:
            return None
        row = self.layout.row_for(at)
        if row != self.guide:
            return None
        heard = packet['asr_events'][0]['transcript']
        for word, variants in _EDIT_TERMS.items():
            pos = self.layout.starts[row]
            if (not pos <= at < pos+len(word) or not self.script.startswith(word, pos)
                    or self.script.find(word) != self.script.rfind(word)
                    or not self.layout.display_lines[row].startswith(word)):
                continue
            for alt in variants:
                if alt in self.script or self.script[pos:at] != alt[:at-pos]:
                    continue
                if (heard.endswith(alt) and len(delta) < len(alt)
                        and self._heard().endswith(alt)):
                    return pos+len(word), 'editing_term'
                # On a strong, clean restart, paint only the literal part of a
                # three-glyph fragment, leaving the uncertain syllable white.
                if (at == pos and len(delta) == 3 and alt.startswith(delta)
                        and delta[0] == word[0] and delta[2] == word[2]
                        and self.after_pause and self.resume_generation is not None
                        and packet['asr_events'][0]['event_id'][2] == self.resume_generation
                        and 0 < self.last_time-self.pause_time <= 1.81):
                    return pos+1, 'editing_literal'
        return None

    def _ahead(self, packet, owner, delta, at, edge):
        """A single exact new window can complete a witnessed pause boundary."""
        joined = self.script[at-3:at+1]+delta
        if (edge and at+1 == edge[0] == packet['recognition_pos'] and owner[1] == edge[1]
                and 0 < packet['capture_time_sec']-edge[2] <= 1.81
                and 2 <= len(delta) <= 4 and _ordinary(delta)
                and self.layout.starts[self.guide] == at+1
                and at+1+len(delta) < self.layout.ends[self.guide]
                and self.script.startswith(delta, at+1)
                and self.guide > 0 and delta not in self.layout.norm_lines[self.guide-1]
                and self.script.find(joined) == self.script.rfind(joined)):
            return at+1+len(delta), 'literal_after_endpoint'
        # A row already on the guide may start with three or more exact
        # characters before a substitution. Stop at the first different glyph.
        if (self.after_pause and self.resume_generation == owner[1]
                and 0 < packet['capture_time_sec']-self.pause_time <= 1.81
                and self.layout.starts[self.guide] == at
                and len(self.windows) == 1 and 3 <= len(delta) <= 5 and _ordinary(delta)):
            n = 0
            while n < len(delta) and self.script[at+n:at+n+1] == delta[n]:
                n += 1
            if (n >= 3 and at+n < self.layout.ends[self.guide]
                    and self.script.find(delta[:n]) == self.script.rfind(delta[:n])):
                return at+n, 'literal_row_start'
        return None

    def _literal(self, packet, edge, before):
        if not self.voiced or before != self.cursor:
            return None
        owner, delta, time = self.voiced[-1]
        if owner[2] != packet['seq'] or time != self.last_time or delta != packet['asr_delta']:
            return None
        if before == 0:
            result = self._opening(packet, owner, delta)
            if result:
                return result
        return (self._editing(packet, delta, before)
                or self._ahead(packet, owner, delta, before, edge)
                or self.brands.recover(self, packet, before))

    def paint_at(self, pos, epoch, advanced, source):
        raw = self.raw(pos)
        row = self.layout.raw_row_for(raw)
        return dict(epoch=epoch, cursor=pos, line_index=row, raw_char_count=raw-self.layout.raw_starts[row],
                    raw_line_length=len(self.layout.display_lines[row]), fresh=advanced,
                    advanced=advanced, reset=False, source=source if advanced else 'hold')

    def publish(self, packet, matched):
        base = packet['reading_progress']
        if (not base or not packet['controller_tick'] or packet['final']
                or packet['seq'] <= self.last_seq or packet['presentation'].get('failure')):
            return
        before = self.cursor if self.cursor is not None else base['cursor']
        blocked = (packet['follow_recovery'].get('atomic_quantity_gate')
                   or getattr(matched, 'numeric_conflicts', ()) or base['reset']
                   or (self.base_epoch is not None and base['epoch'] != self.base_epoch))
        numeric = bool(base.get('unconfirmed_numbers')) and not blocked
        sample = self._observe(packet, blocked, numeric)
        self.brands.observe_sample(sample, blocked or bool(packet['asr_events']))
        blocked = blocked or numeric
        edge = self.boundary
        if blocked or packet['endpoint'] or packet['asr_delta']:
            self.boundary = None
        if blocked or packet['endpoint']:
            self.resume_generation = None
        if packet['endpoint'] and not blocked and not self.mode and not self.gaps:
            events = packet['asr_events']
            owner = _identity(packet, events[-1]) if events else None
            if owner and owner[3] == 'endpoint' and owner[1]+1 == self.generation:
                self.resume_generation = owner[1]+1
                self.boundary = self._endpoint(packet, before)
        if packet['endpoint'] or blocked:
            self.brands.pending = None
            self.brands.restart = self.resume_generation
        super().publish(packet, matched)
        report = packet['follow_recovery']
        trace = report['m13'] = report.pop('m12')
        progress = packet['reading_progress']
        wire = packet['presentation']
        if self.preview:
            if (self.preview['epoch'] != progress['epoch'] or progress['reset']
                    or progress['cursor'] >= self.preview['cursor']):
                self.preview = None
            else:
                self.preview = dict(self.preview, fresh=False, advanced=False, source='hold')
        if (not blocked and not self.mode and not self.gaps and not packet['endpoint']
                and not progress['reset'] and not report['following_local']
                and wire['action'] == 'base' and not self.preview):
            result = self._literal(packet, edge, before)
            if result:
                pos, trace['reason'] = result
                exact = trace['reason'].startswith('literal_') or trace['reason'].endswith('_literal')
                self.preview = self.paint_at(pos, progress['epoch'], True, 'exact_prefix' if exact else 'committed')
        if packet['asr_delta'] and not packet['endpoint']:
            self.resume_generation = None
        if self.preview:
            packet['reading_progress'] = dict(self.preview)
            wire['cursor'] = self.preview['cursor']
            trace['paint_cursor'] = wire['cursor']
        self.brands.protect(self, packet, trace)
