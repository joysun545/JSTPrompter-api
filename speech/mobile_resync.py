"""Mobile revision 16. Recover a live, unambiguous location independently.

Only the presentation cursor moves. ASR history, inference cache and original
matcher diagnostics are not replaced. Skipped text remains unconfirmed.
"""
from speech.mobile_recovery import MobileRecovery
from speech.mobile_bridge import negated, safe_han, sounds_alike


class MobileResync(MobileRecovery):
    # A short replay that ends inside the just-read passage is not a new
    # reading pass. An explicit seek always starts a new session epoch.
    def _anchor(self, tail):
        anchor = super()._anchor(tail)
        if anchor and self.after_pause:
            row, pos, end = anchor
            if (0 < self.cursor-end <= 12 and 0 < self.guide-row <= 3
                    and self.cursor-pos <= 20 and self._witnessed(end-pos, 3)):
                self.repeated = True
                return None
        return anchor

    def _near_repeat(self, packet, delta):
        if (not self.after_pause or not delta or not self._live(packet)
                or packet['reading_progress']['fresh'] or self.mode
                or self.last_time-self.last_motion < 1.8):
            return False
        heard = ''.join(x[3] for x in self.windows)
        for row in range(max(self.start,self.guide-3), self.guide+1):
            pos = self.layout.starts[row]
            if not 6 <= self.cursor-pos <= 20:
                continue
            for n in range(min(self.cursor-pos, len(heard)), 5, -1):
                if pos+n < self.layout.ends[row] or self.cursor-pos-n > 12:
                    continue
                target, query = self.script[pos:pos+n], heard[-n:]
                if (not safe_han(target) or not safe_han(query) or target[0]!=query[0]
                        or not self._witnessed(n,3) or self.script.count(target)!=1
                        or negated(heard[:-n])):
                    continue
                diff = [(a,b) for a,b in zip(target,query) if a != b]
                if len(diff)<=2 and all(sounds_alike(a,b) for a,b in diff):
                    return True
        return False

    def _forward_evidence(self, packet, delta):
        p = packet['reading_progress']
        return (delta and not self.pending and self.mode != 'reread'
                and not packet['endpoint'] and self.brands.held is None
                and not p['reset'] and not p['fresh'] and p['cursor'] <= self.cursor
                and not p.get('unconfirmed_numbers') and not p.get('unconfirmed_spans')
                and not packet['follow_recovery'].get('atomic_quantity_gate')
                and packet['presentation']['action'] == 'base'
                and self.voiced and self.voiced[-1][0][2] == packet['seq']
                and self.voiced[-1][1] == delta and safe_han(delta))

    def _resync(self, packet):
        # A bare timeout, isolated packet, weak endpoint, non-unique word or
        # negative/quantity cannot authorize relocation. Keep it close by.
        if (self.last_time-self.last_motion < 2.4 or len(self.voiced) < 3
                or packet['matcher_advanced'] or self.cursor <= self.layout.starts[self.start]
                or len(self.gaps) >= self.gap_limit):
            return
        heard = self._heard()
        anchor = self._anchor(heard)
        if not anchor:
            return
        row, pos, end = anchor
        n = end-pos
        text = packet['asr_events'][0]['transcript']
        floor = max(self.cursor, (self.preview or {}).get('cursor', 0))
        if (not 0 <= row-self.guide <= 5 or not floor <= pos <= self.cursor+20
                or end-self.cursor > 32 or not self._witnessed(n, 3)
                or not safe_han(self.script[self.cursor:end])
                or not text.endswith(self.script[pos:end]) or negated(text[:-n])
                or self.layout.row_for(end-1) > self.guide+5):
            return
        if floor < pos:
            self.gaps.append([self.raw(floor), self.raw(pos)])
        self.cursor, self.mode, self.reason = end, 'forward', 'verified_live_anchor'
        self.after_pause = False

    def _pace(self, packet, delta):
        super()._pace(packet, delta)
        # A gap left by a replay must not pin the guide to an old row.
        # Only catch up to the line just verified. PhoneRows stages the turns.
        p = packet['reading_progress']
        if (not self.gaps or self.mode or not delta or len(delta)<2 or not self.voiced
                or self.voiced[-1][0][2] != packet['seq'] or not packet['matcher_advanced']
                or not p['fresh'] or not p['advanced'] or p['reset'] or self.pending
                or p.get('unconfirmed_numbers') or packet['presentation']['action']!='base'
                or not safe_han(delta) or self.cursor != packet['recognition_pos']):
            return
        row = self.layout.row_for(self.cursor-1)
        if (self.guide < row <= self.guide+2 and self.cursor-self.layout.starts[row] >= 3
                and self.script[:self.cursor].endswith(delta)
                and self.raw(self.cursor-len(delta)) >= self.gaps[-1][1]):
            self.guide = row
            self.reason = 'verified_gap_continuation'

    repeat_at = None

    def _after_repeat(self, packet, before):
        # A later full suffix may locate us without validating everything
        # between the replay and the new location. Keep that gap unpainted.
        p = packet['reading_progress']
        end = p['cursor']
        if self.repeat_at is None or end == before:
            return
        start, stamp = self.repeat_at
        self.repeat_at = None
        if (start != before or self.mode or self.gaps or self.preview or self.pending
                or not 10 <= end-before <= 32 or not 0 < self.last_time-stamp <= 9
                or not p['fresh'] or p['reset'] or not p['advanced'] or packet['endpoint']
                or p.get('unconfirmed_numbers') or p.get('unconfirmed_spans')
                or not safe_han(self.script[before:end]) or not packet['matcher_advanced']):
            return
        row = self.layout.row_for(end-1)
        pos = self.layout.starts[row]
        target = self.script[pos:end]
        heard = ''.join(x[3] for x in self.windows)
        if pos-before < 4 or self.layout.row_for(before) >= row or heard.endswith(self.script[before:end]):
            return
        if (not self._live(packet) or len(target)<5 or not self._witnessed(len(target),3)
                or not heard.endswith(target) or self.script.find(target)!=self.script.rfind(target)
                or not packet['asr_events'][0]['transcript'].endswith(target)
                or negated(heard[:-len(target)])):
            # The underlying observer may already have accepted a distant
            # location. That alone is not proof of any intervening words.
            self.gaps.append([self.raw(before),self.raw(end)])
            self.reason='unverified_after_repeat'
            return
        while pos>before and heard.endswith(self.script[pos-1:end]):
            pos-=1
        if pos>before:
            self.gaps.append([self.raw(before),self.raw(pos)])
            self.guide=max(self.guide,row)
            self.reason='verified_after_repeat'

    def _recover(self, packet, delta, matched, local):
        before = self.cursor
        self.repeated = self._near_repeat(packet, delta)
        super()._recover(packet, delta, matched, local)
        if self.cursor == before and self._forward_evidence(packet, delta):
            self._resync(packet)
        if (self.repeated and self.cursor == before and packet['reading_progress']['cursor'] == before
                and not packet['reading_progress']['fresh'] and not self.mode):
            self.reason = 'recent_phrase_repeat'
            self.repeat_at = (before, self.last_time)
        elif delta:
            self._after_repeat(packet, before)

    adjacent = None

    def publish(self, packet, matched):
        if self.adjacent:
            self.adjacent.check_tail(self.cursor)
        super().publish(packet, matched)
        report = packet['follow_recovery']
        if 'm15' in report:
            report['m16'] = report.pop('m15')
            progress = packet['reading_progress']
            gap = self.adjacent and self.adjacent.skipped_tail
            if gap and progress['cursor'] >= gap[1] and progress['fresh'] and progress['advanced']:
                self.adjacent.skipped_tail = None
                left,right = map(self.raw, gap)
                prior = progress.get('unconfirmed_spans', [])
                if len(prior) < self.gap_limit and (not prior or prior[-1][1] <= left):
                    self.gaps.append([left,right])
                    progress['unconfirmed_spans'] = [*prior, [left,right]]
                    report['m16']['skipped_tail'] = list(gap)
