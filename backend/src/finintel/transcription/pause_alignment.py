"""把停顿和分段识别结果映射到当前正文。歧义处只保留已有片界。"""

import re
from difflib import SequenceMatcher

from .alignment import TranscriptWordTime


def phrases(text: str) -> list[int]:
    offsets = [0]
    for m in re.finditer(r"[，。！？!?、；：;:…\n]+|(?<!\d)[,.](?!\d)", text):
        if text[m.end() :].strip() and text[offsets[-1] : m.start()].strip():
            offsets.append(m.end())
    return offsets


def speech_times(text: str, start: int, end: int, onsets: object) -> list[TranscriptWordTime]:
    if (
        not text.strip()
        or not isinstance(onsets, list)
        or not onsets
        or len(onsets) > 220
        or any(type(x) is not int or x < 0 or start + x >= end for x in onsets)
        or len(set(onsets)) != len(onsets)
        or min(onsets) != onsets[0]
    ):
        return []
    offsets = phrases(text)
    if len(offsets) > len(onsets):
        offsets = [0] + [idx for idx in offsets[1:] if text[idx - 1] in "。！？!?；"]
    if len(offsets) > len(onsets):
        offsets = [0]
    onsets = sorted(onsets[: len(offsets)])
    result = []
    for i, offset in enumerate(offsets):
        a = start + onsets[i]
        b = start + onsets[i + 1] if i + 1 < len(offsets) else end
        if b - a >= 40:
            result.append(TranscriptWordTime(offset=offset, until=offset + 1, start_ms=a, end_ms=b))
    return result


def align_clips(text: str, clips: list[tuple[str, int, int, list[int]]]) -> list[list[int]]:
    """历史稿仅接受按顺序匹配的连续文本锚点，不覆盖原稿。"""
    target = [i for i, c in enumerate(text) if c.isalnum()]
    source = ""
    anchors = []
    for body, a, b, onsets in clips:
        chars = [i for i, c in enumerate(body) if c.isalnum()]
        for point in speech_times(body, a, b, onsets):
            index = next((j for j, k in enumerate(chars) if k >= point.offset), None)
            if index is not None:
                anchors.append((len(source) + index, len(source) + len(chars), point))
        source += "".join(body[i] for i in chars)
    original = "".join(text[i] for i in target)
    matches = SequenceMatcher(None, source, original, autojunk=False).get_matching_blocks()
    out: list[list[int]] = []
    for pos, limit, point in anchors:
        for block in matches:
            first = max(pos, block.a)
            if first > pos + 1 or min(limit, block.a + block.size) - first < 2:
                continue
            index = target[block.b + first - block.a]
            if not out or (index > out[-1][0] and point.start_ms >= out[-1][3]):
                out.append([index, index + 1, point.start_ms, point.end_ms])
            break
    return out
