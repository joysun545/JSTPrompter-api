"""Opt-in compact-screen projection. The matcher and its high-water stay independent.

The old local observer is intentionally small. If speech resumes outside it,
collect a second, bounded stream of literal evidence. Only a unique new span
can open a recovery pass. One reply is emitted per accepted audio packet.
"""
from bisect import bisect_right
from collections import deque

from speech.alignment_v0411 import normalize_alignment
from speech.mobile_terms import ENGLISH, HAN, brand_context, term_at

MIN_ANCHOR = 6


class MobileFollow:
    gap_limit = 16

    def __init__(self, layout, start_index):
        self.layout = layout
        self.script = layout.script
        self.start = start_index
        self.ends = [g[1] for g in layout.groups]
        self.windows = deque(maxlen=8)
        self.raw_script = ''.join(layout.display_lines)
        self.pending = None
        self.unconsumed = 0
        self.pause_time = None
        self.after_pause = False
        self.last_seq = -1
        self.last_time = self.last_motion = 0
        self.mode = None
        self.cursor = self.guide = None
        self.gaps = []
        self.serial = 0
        self.base_epoch = None
        self.reason = 'base'

    def raw(self, cursor):
        # A cursor includes trailing punctuation, never half a normalized atom.
        n = bisect_right(self.ends, cursor)
        return self.layout.groups[n - 1][3] if n else 0

    def _window(self, packet):
        now = packet['capture_time_sec']
        if packet['endpoint'] or packet['controller_evidence_suppressed']:
            # A final syllable cannot advance the UI on a silence tick.
            # Retain only the hypothetical frontier for a subsequent live,
            # literal continuation. A new boundary, seek or timeout cancels it.
            self.pending = None
            suffix = normalize_alignment(packet['asr_delta'])
            if (len(suffix) == 1 and HAN.fullmatch(suffix) and self.windows
                    and now - self.last_time < 1.5):
                heard = ''.join(x[1] for x in self.windows) + suffix
                at = self.cursor
                if (packet['recognition_pos'] == at+1 and self.script[at:at+1] == suffix
                        and self._witnessed(min(4, len(heard)-1))
                        and self.script[:at+1].endswith(heard[-3:])):
                    self.pending = (at, at+1, now)
                else:
                    origin = at
                    if (self.layout.ends[self.layout.row_for(at)] == at+1
                            and packet['recognition_pos'] == at+1 and HAN.fullmatch(self.script[at:at+1])):
                        origin += 1
                    end = term_at(self.script, origin, heard, lambda n:self._witnessed(n-1), True)
                    if end:
                        self.pending = (at, end, now)
            self.windows.clear()
            self.unconsumed = 0
            self.pause_time = now
            self.after_pause = True
            return ''
        if not packet['asr_events']:
            return ''
        event = packet['asr_events'][-1]
        if (event['kind'] != 'window' or event['is_final'] or event['padding_samples']
                or event['event_id'][3] != packet['seq'] or len(packet['asr_events']) != 1):
            self.windows.clear()
            return ''
        delta = normalize_alignment(event['asr_delta'])
        if not delta:
            return ''
        if now - self.last_time > 1.81:
            self.windows.clear()
            self.unconsumed = 0
        if self.pause_time is not None and now-self.pause_time > 8:
            self.after_pause = False
        self.last_time = now
        self.unconsumed += len(delta)
        self.windows.append((now, delta[-24:], event['window_rms'], event['asr_delta'][-24:]))
        return delta

    def _witnessed(self, length, minimum=2):
        """Count different contributing windows, including the newest delta."""
        count = voiced = 0
        for time, part, level, _ in reversed(self.windows):
            if self.last_time - time > 4.21:
                return False
            count += 1
            voiced += level >= .007
            length -= len(part)
            if length <= 0:
                return count >= minimum and voiced >= 2
        return False

    def _anchor(self, tail):
        for n in range(min(len(tail), 20), MIN_ANCHOR - 1, -1):
            word = tail[-n:]
            if not HAN.fullmatch(word) or not self._witnessed(n):
                continue
            pos = self.script.find(word)
            if pos < 0 or self.script.find(word, pos + 1) >= 0:
                continue
            row = self.layout.row_for(pos)
            if pos != self.layout.starts[row] or row < self.start:
                continue
            end = pos + n
            if end >= self.layout.ends[row] or n >= 8:
                return row, pos, end
        return None

    def _terms(self, packet, tail, delta):
        # An endpoint may have completed the previous row. Do not paint a
        # missing syllable solely because time passed or a new segment began.
        at = self.cursor
        if self.pending is not None:
            original, end, time = self.pending
            span = packet['capture_time_sec']-time
            if at != original or span > 3.6:
                self.pending = None
            elif (len(tail) >= 3 and self._witnessed(len(tail))
                  and HAN.fullmatch(tail) and self.script.startswith(tail, end)):
                self.pending = None
                self.mode, self.cursor = 'forward', end+len(tail)
                self.reason = 'verified_after_pause'
                return True
        # A clean spelling across several windows repairs an earlier masked
        # English name. It does not authorize rewinding to any other word.
        if self.after_pause and self.gaps:
            a, b = self.gaps[-1]
            name = self.raw_script[a:b].strip().lower()
            if (ENGLISH.fullmatch(name) and tail.endswith(name)
                    and self._witnessed(len(name), 3)
                    and self.layout.canonical_at_raw(b) < at
                    and self.layout.canonical_at_raw(b) == packet['reading_progress']['cursor']
                    and abs(packet['presentation']['visible_index']-self.layout.raw_row_for(a)) <= 1
                    and packet['reading_progress']['fresh']):
                self.gaps.pop()
                self.cursor = self.layout.canonical_at_raw(b)
                # The native tracker itself has just confirmed these letters.
                # Release immediately at that exact position. A forward target
                # outside the local row is not sufficient for this handshake.
                self.guide = min(self.guide, packet['presentation']['visible_index'])
                self.reason = 'confirmed_spelling'
                self.mode = None
                return True
        if self.script[at:at+1].isascii() and self.script[at:at+1].isalpha():
            raw = ''.join(x[3] for x in self.windows).strip()
            context = brand_context(self.script, at, tail, raw,
                                    self.raw_script[self.raw(at):self.raw(at+20)], self._witnessed)
            if context:
                name_end, end, exact = context
                if not exact:
                    if len(self.gaps) >= self.gap_limit:
                        return False
                    self.gaps.append([self.raw(at), self.raw(name_end)])
                self.mode, self.cursor = 'forward', end
                self.reason = 'mixed_term' if exact else 'mixed_term_masked'
                return True
        if len(tail) < 4 or not HAN.fullmatch(delta):
            return False
        # A missed final glyph of the preceding row must have independent
        # support from the old matcher, never from the spelling dictionary.
        if (self.layout.ends[self.layout.row_for(at)] == at+1
                and packet['recognition_pos'] == at+1 and HAN.fullmatch(self.script[at:at+1])):
            at += 1
        end = term_at(self.script, at, tail, self._witnessed)
        if end and end > self.cursor and self.layout.row_for(end-1) <= self.guide+2:
            self.mode, self.cursor = 'forward', end
            self.reason = 'whole_term'
            return True
        return False

    def _recover(self, packet, delta, matched, local):
        if not delta:
            return
        tail = ''.join(x[1] for x in self.windows)
        now = packet['capture_time_sec']
        stalled = now - self.last_motion >= 1.8
        anchor = self._anchor(tail) if self.after_pause or self.mode or (local and stalled) else None
        if anchor:
            row, pos, end = anchor
            if (packet['window_rms'] >= .006 and self.after_pause and 2 <= self.guide - row <= 16 and end < self.cursor
                    and self._witnessed(end - pos, 3)):
                self.mode, self.cursor, self.guide = 'reread', end, row
                self.gaps = [pair for pair in self.gaps if pair[1] <= self.raw(pos)]
                self.reason = 'unique_reread'
                self.after_pause = False
                return
            if (packet['window_rms'] >= .006 and local and stalled and self.cursor <= pos and 0 <= row - self.guide <= 5
                    and pos - self.cursor <= 20 and packet['matcher_advanced']
                    and end == packet['recognition_pos']
                    and HAN.fullmatch(self.script[self.cursor:end])):
                if pos > self.cursor:
                    if len(self.gaps) >= self.gap_limit:
                        return
                    self.gaps.append([self.raw(self.cursor), self.raw(pos)])
                self.mode, self.cursor = 'forward', end
                self.reason = 'unique_forward'
                self.after_pause = False
                return
        if self._terms(packet, tail, delta):
            self.after_pause = False
            return
        if not self.mode:
            return
        # No carry from a previous endpoint. Only newly committed nearby
        # speech can continue a pass. A stale high-water never authorizes it.
        hi = packet['recognition_pos']
        if (self.mode == 'forward' and packet['matcher_advanced']
                and 0 < hi - self.cursor <= 8
                and getattr(matched, 'controller_confidence', 0) >= .80
                and getattr(matched, 'controller_evidence_chars', 0) >= hi - self.cursor
                and packet['candidate']['start'] <= self.cursor
                and HAN.fullmatch(self.script[self.cursor:hi])
                and tail.endswith(self.script[max(self.cursor, hi-2):hi])
                and any(item[2] >= .007 for item in list(self.windows)[-3:])):
            self.cursor = hi
            self.reason = 'fresh_connected'
            self.after_pause = False
            return
        for n in range(min(10, len(tail), self.unconsumed), 0, -1):
            if (n < len(delta) or not HAN.fullmatch(tail[-n:])
                    or not self.script.startswith(tail[-n:], self.cursor)):
                continue
            if self._witnessed(n) or (not self.after_pause and n == len(delta)
                                       and packet['window_rms'] >= .007):
                self.cursor += n
                self.reason = 'literal_continuation'
                self.after_pause = False
                break

    def _frame(self, epoch, reset, advanced):
        raw = self.raw(self.cursor)
        row = self.layout.raw_row_for(raw)
        return dict(epoch=epoch, cursor=self.cursor, line_index=row,
                    raw_char_count=raw-self.layout.raw_starts[row],
                    raw_line_length=len(self.layout.display_lines[row]),
                    source='committed' if advanced else 'hold',
                    advanced=advanced, fresh=advanced, reset=reset)

    def _pace(self, packet, delta):
        """Only follow a real in-row commit. Never roll on a timer or on a
        prediction that the next line may be read. Do not touch paint."""
        base = packet['reading_progress']
        row = self.layout.row_for(max(0, base['cursor']-1))
        lag = row - self.guide
        if not delta or not 1 <= lag <= 3 or self.mode or self.gaps:
            return
        if (not base['advanced'] or not base['fresh'] or base['reset']
                or base['source'] != 'committed' or base.get('unconfirmed_numbers')
                or packet['follow_recovery'].get('atomic_quantity_gate')
                or packet['follow_recovery']['following_local']
                or packet['recognition_pos'] != base['cursor']
                or not packet['matcher_advanced']):
            return
        cue = packet['controller']
        if (not cue['speech_active'] or not cue['fresh_match'] or not cue['trusted_match']
                or cue['pause_duration_sec'] > .4 or packet['window_rms'] < .006):
            return
        prefix = self.script[self.layout.starts[row]:base['cursor']]
        length = len(self.layout.norm_lines[row])
        prev = len(self.layout.norm_lines[row-1])
        if (len(prefix) < 2 or (lag == 1 and (length > 6 or prev > 6))
                or not HAN.fullmatch(prefix) or not prefix.endswith(delta)
                or self.script.find(prefix) != self.script.rfind(prefix)):
            return
        # Keep the full guide-to-target region on the established numeric
        # policy. A quantity or ordinal may occur outside the current prefix.
        if not HAN.fullmatch(self.script[self.layout.starts[self.guide]:self.layout.ends[row]]):
            return
        self.guide += 1
        self.reason = 'short_row_catchup'

    def publish(self, packet, matched):
        wire, base = packet['presentation'], packet['reading_progress']
        if (not base or not packet['controller_tick'] or packet['final']
                or packet['seq'] <= self.last_seq or wire.get('failure')):
            return
        self.last_seq = packet['seq']
        if self.cursor is None:
            self.cursor, self.guide = base['cursor'], wire['visible_index']
            self.serial = int(base['epoch'].rsplit(':', 1)[1])
        before, prev = self.cursor, self.guide
        base_reset = self.base_epoch is not None and base['epoch'] != self.base_epoch
        self.base_epoch = base['epoch']
        self.reason = 'hold' if self.mode else 'base'
        # Numeric conflicts invalidate the entire candidate, including any
        # deferred suffix. A fresh reading epoch cannot spend old evidence.
        blocked = (base.get('unconfirmed_numbers') or packet['follow_recovery'].get('atomic_quantity_gate')
                   or getattr(matched, 'numeric_conflicts', ()))
        if blocked or base_reset:
            self.pending = None
            self.unconsumed = 0
            # The original observer can rebase mid-phrase while we are
            # independently following a different location. Preserve only
            # the literal rewind witnesses from this same pause in that case.
            if blocked or not (self.mode and self.after_pause and base['cursor'] < before):
                self.windows.clear()
                self.after_pause = False
        delta = '' if blocked else self._window(packet)
        self._recover(packet, delta, matched, packet['follow_recovery']['following_local'])
        rewind = self.reason in ('unique_reread', 'confirmed_spelling')
        # If the local tracker independently resumed at this same point,
        # hand control back without requesting a seek or resetting ASR.
        if (self.mode and not rewind and base['cursor'] >= self.cursor
                and (self.mode != 'reread' or (base['cursor'] - self.cursor <= 2
                                               and wire['visible_index'] <= self.guide+1))
                and base['fresh'] and not packet['endpoint']):
            self.mode = None
            self.reason = 'base_rejoined'
        if self.mode:
            if self.cursor != before:
                self.guide = max(self.guide, self.layout.row_for(max(0, self.cursor-1)))
        else:
            self.cursor = base['cursor']
            if base_reset and not rewind and self.cursor < before:
                self.gaps = [gap for gap in self.gaps if gap[1] <= self.raw(self.cursor)]
                self.guide = wire['visible_index']
            else:
                self.guide = max(self.guide, wire['visible_index'])
        if not (rewind or base_reset):
            self._pace(packet, delta)
        reset = rewind or (base_reset and not self.mode)
        if reset:
            self.serial += 1
        if self.cursor != before:
            self.unconsumed = 0
            self.last_motion = packet['capture_time_sec']
        epoch = base['epoch'].rsplit(':', 1)[0] + ':' + str(self.serial)
        trace = dict(mode=self.mode or 'base', reason=self.reason,
                     original_guide=wire['visible_index'], original_cursor=base['cursor'])
        packet['follow_recovery']['m12'] = trace
        if (not self.mode and not self.gaps and self.guide == wire['visible_index']
                and epoch == base['epoch'] and not rewind):
            return
        if self.mode:
            progress = self._frame(epoch, reset, self.cursor != before)
        else:
            progress = dict(base, epoch=epoch, reset=reset)
        if self.gaps:
            progress['unconfirmed_spans'] = list(self.gaps)
        # Preserve the independent recognition_pos, controller and follow_input
        # in the diagnostic log. They must never masquerade as a new ASR result.
        packet.update(reading_progress=progress, display_line_index=self.guide,
                      reading_cursor=self.cursor if self.mode else packet['reading_cursor'],
                      reading_advanced=progress['advanced'] if self.mode else packet['reading_advanced'],
                      switched=prev != self.guide)
        wire.pop('handoff', None)
        wire.update(epoch=epoch, cursor=self.cursor, base_line_index=self.guide,
                    visible_index=self.guide, action='epoch_reset' if reset else 'base',
                    reset=reset, changed=prev != self.guide, proof_id=None, event_id=None)
