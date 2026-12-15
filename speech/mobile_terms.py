"""Directional whole-term evidence. Never rewrite the source or ASR transcript."""
import re

# The intended spelling must occur at the current reading position. A generic
# syllable substitution would turn unrelated nouns (and quantities) green.
VARIANTS = {
    '精选金句': ('精选京剧', '精选金剧', '精选金距', '精选京句'),
    '提炼金句': ('提炼京剧', '提炼金剧', '提炼京句'),
    '规划分镜': ('规划分进', '规划分净', '规划分境'),
    '设计分镜': ('设计分进', '设计分境'),
    '镜头转场': ('镜头转长',), '转场编排': ('转长编排', '转厂编排'),
    '字幕校对': ('字墨校队', '字幕校队', '字母校对', '字慕校对'),
    '字幕时间轴': ('字母时间轴', '字慕时间轴'),
    '智能编导': ('智冷编导', '智能编到'),
    '语义段落': ('语意段落',), '口播节奏': ('口波节奏',),
    '产品追溯': ('产品追诉', '产品追速'), '质量追溯': ('质量追诉', '质量追速'),
    '售后服务': ('受后服务', '售候服务'), '物料清单': ('勿料清单', '误料清单'),
    '设备激活': ('设备激火', '设备集火'), '批次追溯': ('批次追诉', '批次追速'),
}
MIXED = re.compile(r'([a-z]{3,16})(智能1键|智能编导|智能剪辑|智能提词)')
HAN = re.compile(r'[\u3400-\u9fff]+')
ENGLISH = re.compile('[a-z]{3,16}')


def term_at(script, cursor, heard, witnessed, boundary=False):
    """Recover one local term, allowing its literal prefix to be painted."""
    for word, variants in VARIANTS.items():
        for offset in range(min(cursor, len(word)-1)+1):
            pos = cursor-offset
            end = pos+len(word)
            if not script.startswith(word, pos) or script.find(word) != script.rfind(word):
                continue
            # Ambiguous alternatives in the same manuscript get no alias.
            for variant in variants:
                if variant in script or variant[:offset] != word[:offset]:
                    continue
                if not heard.endswith(variant) or not witnessed(len(variant)):
                    continue
                if boundary and not (variant[:-1].startswith(word[:2]) or variant[::2] == word[::2]):
                    continue
                return end
    return None


def brand_context(script, cursor, heard, raw_heard, raw_script, witnessed):
    """An unclear spoken brand is a *gap*, never a transcription of the brand."""
    m = MIXED.match(script, cursor)
    if not m or script[cursor-1:cursor].isdigit() or not raw_script.lstrip().lower().startswith(m[1]):
        return None
    brand, phrase = m.groups()
    compact = ''.join(raw_script.lower().split())
    if '1' in phrase and (not compact.startswith(brand+'智能一键') or not raw_heard.endswith('一键')):
        return None
    # An exact lexical keyword after an identifiable English run supports
    # only that keyword. Never equate two brands or two quantities.
    for suffix in (phrase, '智冷'+phrase[2:]):
        if not heard.endswith(suffix):
            continue
        prefix = heard[:-len(suffix)]
        voice = re.search(r'[a-z]{3,16}$', prefix)
        if not voice or not witnessed(len(suffix)+len(voice[0]), 3):
            continue
        if prefix[max(0, voice.start()-1):voice.start()].isdigit():
            continue
        if voice[0] != brand and voice[0] in script:
            continue
        # Different names paired with the same feature are ambiguous.
        if any(match.end()!=m.end() and match[1]!=brand and match[2]==phrase for match in MIXED.finditer(script)):
            continue
        return (cursor+len(brand), m.end(), voice[0] == brand)
    return None
