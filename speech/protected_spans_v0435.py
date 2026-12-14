"""Conservative raw quantity/identifier boundaries for ordinary-edit evidence.

This is not a POS tagger or a replacement number normalizer.  Classification
precedes the accepted raw/canonical map.  Unknown Han continuations remain
opaque through a declared phrase boundary; display lines never define one.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re
import unicodedata

from speech.reading_progress_v0423 import _LineMap

RULE_VERSION = 'v0435-protection-v2-phrase-5'
_HAN = re.compile(r'[\u3400-\u9fff]')
_DIGITS = '0-9零〇○一二两三四五六七八九十百千万亿'
_NUMBER = re.compile(rf'[-−负+＋正]?(?:[{_DIGITS}]+(?:[,，][0-9]+)*(?:[.点][{_DIGITS}]+)?|[.点][{_DIGITS}]+)')
# Grouping/quotation marks are not trusted unit ends: quantities may use
# parenthesized or quoted measurement names.  Only clause punctuation ends
# an otherwise opaque continuation.
_STOP = frozenset('，。！？；、,:;!?')
_MATH_FOLLOW = ('平方', '立方', '倒数', '次方', '百分比')
# A closed grammar, deliberately no aliases or unit conversion.  Exact raw
# identities remain distinct even if the legacy canonical text is identical.
UNITS = tuple(sorted(set(('毫米 厘米 分米 千米 公里 海里 米 微米 纳米 '
    '微克 毫克 千克 公斤 公斤力 千克力 克 斤 吨 '
    '毫秒 秒 分钟 小时 天 日 周 月 年 '
    '摄氏度 华氏度 度 瓦 千瓦 兆瓦 毫瓦 安 毫安 伏 千伏 欧姆 赫兹 '
    '平方毫米 平方厘米 平方分米 平方米 平方千米 平方公里 '
    '立方毫米 立方厘米 立方米 立方千米 毫升 升 '
    '米每秒 米/秒 公里每小时 公里/小时 千米每小时 千米/小时 '
    '毫克每升 毫克/升 克每升 克/升 '
    '个 台 件 次 批 份 张 只 辆 人 位 套 组 支 块 项 条 本 号 号线 级 步 '
    'nm μm µm mm cm dm m km mg g kg t ms s min h d '
    'mW MW kW W mA A mV V kV Hz kHz MHz ℃ ℉ % ％ '
    'm² km² m³ m/s km/h mg/L g/L').split()), key=lambda value: (-len(value), value)))
_ASCII = re.compile(r'[A-Za-z0-9]+(?:[-_.:/@\\][A-Za-z0-9]+)*')


@dataclass(frozen=True)
class ProtectedSpan:
    kind: str
    start: int
    end: int
    canonical_start: int
    canonical_end: int
    raw: str
    reason: str
    conflict: bool = False
    opaque: bool = False


def _phrase_end(raw, begin):
    """A conservative raw phrase grammar, not inferred Chinese word ends.

    Include the 的 separator itself, and never split a declared mathematical
    suffix.  Without one, unknown Han material stays protected to punctuation.
    """
    index = begin
    while index < len(raw) and raw[index] not in _STOP:
        if raw[index] == '的':
            follow = index + 1
            # Grouping/operators/format controls may format a mathematical
            # continuation.  They cannot turn 的（平方…） or 的\u200b平方…
            # into an ordinary phrase whose unit letters seed an anchor.
            while (follow < len(raw) and raw[follow] not in _STOP
                   and not raw[follow].isalnum()):
                follow += 1
            if not raw.startswith(_MATH_FOLLOW, follow):
                return index + 1
        index += 1
    return index


class ProtectionMap:
    def __init__(self, raw):
        self.raw = str(raw)
        self.mapping = _LineMap(self.raw)
        self.canonical = self.mapping.canonical
        self.spans = self._classify()
        self.positions = frozenset(index for span in self.spans
            for index in range(span.canonical_start, span.canonical_end))

    def _project(self, kind, start, end, reason, *, opaque=False, atom_boundary=None):
        groups = [group for group in self.mapping.groups
                  if group[2] < end and group[3] > start and group[1] > group[0]]
        if not groups:
            return None
        conflict = any(group[2] < start or group[3] > end for group in groups)
        if atom_boundary is not None:
            conflict |= any(group[2] < atom_boundary < group[3] for group in groups)
        # NFKC-compatible symbols are retained exactly, never treated as an
        # independently certified identity merely because the old map folds.
        return ProtectedSpan(kind, start, end, min(g[0] for g in groups),
            max(g[1] for g in groups), self.raw[start:end], reason,
            bool(conflict), bool(opaque or conflict))

    def _classify(self):
        raw = self.raw
        records = []
        covered = set()
        # Compact ASCII, models, paths and addresses retain their raw
        # connectors and case.  Pure alphabetic fragments remain opaque.
        for token in _ASCII.finditer(raw):
            if not any(char.isalpha() for char in token.group()):
                continue
            value = token.group()
            kind = 'identifier' if any(char.isdigit() for char in value) else 'opaque'
            end = token.end()
            continuation = end < len(raw) and raw[end] not in _STOP
            if continuation:
                end = _phrase_end(raw, end)
            item = self._project(kind, token.start(), end,
                'raw_ascii_identity' + (':opaque_phrase_continuation' if continuation else ''),
                opaque=kind == 'opaque' or continuation)
            if item:
                records.append(item)
                covered.update(range(token.start(), end))
        for token in _NUMBER.finditer(raw):
            start, numeric_end = token.span()
            if any(index in covered for index in range(start, numeric_end)):
                continue
            if start and raw[start-1] == '第':
                start -= 1
            choices = []
            # Raw numeral regex can consume a unit's 千/万 prefix.  Choose
            # the longest declared unit before mapping, retain any map
            # conflict as opaque rather than altering legacy normalization.
            for boundary in range(token.start() + 1, numeric_end + 1):
                if not _NUMBER.fullmatch(raw[token.start():boundary]):
                    continue
                for unit in UNITS:
                    if raw.startswith(unit, boundary):
                        choices.append((len(unit), boundary + len(unit), boundary, unit))
            if choices:
                _, end, boundary, _ = max(choices, key=lambda choice: (choice[0], choice[1]))
                kind, reason, opaque = 'quantity', 'declared_unit', False
            else:
                end, boundary = numeric_end, numeric_end
                kind, reason, opaque = 'opaque', 'unknown_number_structure', True
            # A short unit prefix never certifies a longer unknown Han name.
            # Keep the entire adjacent raw continuation through an explicit
            # grammatical/punctuation boundary.  This also conservatively
            # protects numeral-bearing ordinary words without whitelisting.
            if end < len(raw) and raw[end] not in _STOP:
                end = _phrase_end(raw, end)
                reason += ':opaque_phrase_continuation'
                opaque = True
            elif kind == 'opaque':
                end = max(end, _phrase_end(raw, end))
            item = self._project(kind, start, end, reason, opaque=opaque, atom_boundary=boundary)
            if item:
                records.append(item)
                covered.update(range(start, end))
        # Compatibility/unrecognized non-Han letters and digits are not
        # silently an ordinary region, even if the numeral regex missed them.
        for index, char in enumerate(raw):
            folded = unicodedata.normalize('NFKC', char)
            if index not in covered and (char.isnumeric() or
                    (char.isalnum() and not _HAN.fullmatch(char)) or
                    any(c.isascii() and c.isalnum() for c in folded)):
                item = self._project('opaque', index, _phrase_end(raw, index + 1),
                                     'unknown_compatibility_identity', opaque=True)
                if item:
                    records.append(item)
                    covered.update(range(item.start, item.end))
        return tuple(sorted(records, key=lambda span: (span.start, span.end, span.kind)))

    def edit_touches(self, start, end):
        if start == end:
            return any(span.canonical_start <= start <= span.canonical_end for span in self.spans)
        return any(start < span.canonical_end and end > span.canonical_start for span in self.spans)

    def veto(self, query, operations):
        """True means refuse an ordinary-edit proof, on either raw side.

        Exact canonical operations alone cannot certify changed raw identities
        such as mW/MW or A-01/A01.  The whole participating protected entity
        must be identically mapped to a whole entity on the opposite side.
        """
        if not isinstance(query, ProtectionMap):
            query = ProtectionMap(query)
        exact_pairs = set()
        for q0, q1, t0, t1, exact in operations:
            if not exact:
                if self.edit_touches(t0, t1) or query.edit_touches(q0, q1):
                    return True
            elif q1-q0 == t1-t0 == 1:
                exact_pairs.add((q0, t0))
        if not exact_pairs:
            return False
        for source, target, invert in ((query, self, False), (self, query, True)):
            for span in source.spans:
                seen = [(t, q) if invert else (q, t) for q, t in exact_pairs]
                seen = [(q, t) for q, t in seen if span.canonical_start <= q < span.canonical_end]
                if not seen:
                    continue
                # Partial/opaque boundary conflicts are never a new exact
                # entity certificate.  This is deliberately conservative.
                if span.conflict or len(seen) != span.canonical_end-span.canonical_start:
                    return True
                offset = seen[0][1] - seen[0][0]
                if any(t-q != offset for q, t in seen):
                    return True
                partners = [other for other in target.spans
                    if other.canonical_start == span.canonical_start + offset
                    and other.canonical_end == span.canonical_end + offset
                    and other.raw == span.raw and not other.conflict]
                if not partners:
                    return True
        return False
