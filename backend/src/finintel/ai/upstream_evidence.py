"""仅按上游候选模板的版本标记核验。错误提示不给修复轮拼入原文。"""

import re
from collections.abc import Iterator
from typing import Any

from finintel.ai.models import PromptEnvelope

WINDOW_POLICY = "window-proof-v2"
ALIAS_POLICY = "term-pair-v1"
BOUNDARY_POLICY = "spoken-boundary-v2"

# 相同的数值不能跨单位或跨片补全。只约束明确的中文金额，不把“千万不要”当金额。
_CN_AMOUNT = re.compile(
    r"[零〇一二两三四五六七八九十百千万亿\d]+(?:万亿|亿|万)(?:多|余)?(?:美元|港元|元)"
)
_HYPOTHESIS = re.compile(r"届时|到时候|假如|假设|如果|模拟|你又会|你会说|比如|有人问|观众问|网友问")
_SELF_TRADE = re.compile(
    r"(?:博主|主播)(?:表示|称|说|透露|自述|承认|解释)?[，：“]*(?:自己|本人|我)?"
    r"(?:刚刚|刚才|刚|已经|已)(买|卖)(?:入|出|了)?(?!书)"
)


def window_issues(text: str, source: str) -> Iterator[tuple[str, str]]:
    amounts = {
        m[0]
        for m in _CN_AMOUNT.finditer(text)
        if re.search("[零〇一二两三四五六七八九十百千]", m[0])
    }
    if amounts - {m[0] for m in _CN_AMOUNT.finditer(source)}:
        yield "live_amount", "删除无法逐字对应的中文总额，保留明确的分项或只写资金方向。"
    for match in _SELF_TRADE.finditer(text):
        if _HYPOTHESIS.search(re.split(r"[。！？；]", text[: match.start()])[-1]):
            continue
        if re.match(r"(?:了)?(?:一本|这本|那本)?书", text[match.end() :]):
            continue
        # “我刚买了呀”可能是模拟听众或转述的留言，不独立支持博主成交。
        action = match[1]
        if not any(
            not _HYPOTHESIS.search(source[max(0, m.start() - 64) : m.start()])
            and not re.match(r"(?:一本|这本|那本)?书|吗|么|[？?]", source[m.end() :])
            for m in re.finditer(
                r"我(?:自己|本人)?(?:刚刚|刚才|刚|已经|已)?" + action + r"(?:了|入|出)", source
            )
        ):
            yield (
                "live_speaker",
                "模拟或转述中的第一人称不能证明本人交易。删去成交断言，保留假设及回应对象。",
            )
            break


def unverified_terms(env: PromptEnvelope, output: dict[str, Any]) -> list[int]:
    """只判断本次消息中能证明的词对，完整词库的歧义仍由采纳层拦截。"""
    visible: dict[str, set[str]] = {}
    terms = set()
    personal = env.creator_context.get("aliases", {})
    if not isinstance(personal, dict):
        raise ValueError("校对输入缺少有效的个人词对")
    for entry in (
        *env.glossary,
        *({"term": term, "aliases": aliases} for term, aliases in personal.items()),
    ):
        term = entry.get("term")
        if not isinstance(term, str):
            continue
        terms.add(term)
        aliases = entry.get("aliases", [])
        if not isinstance(aliases, list) or not all(isinstance(a, str) for a in aliases):
            raise ValueError("校对别名格式错误")
        for alias in aliases:
            visible.setdefault(alias, set()).add(term)
    segments = env.payload.get("segments")
    if (
        not isinstance(segments, list)
        or len(segments) != 1
        or not isinstance(segments[0], dict)
        or not isinstance(segments[0].get("raw_text"), str)
    ):
        raise ValueError("校对目标原稿不完整")
    raw = segments[0]["raw_text"]
    return [
        i
        for i, item in enumerate(output["proposals"])
        if not item["uncertain"]
        and (
            item["original"] in terms
            or visible.get(item["original"]) != {item["replacement"]}
            or item["original"] not in raw
            or raw.find(item["original"]) != raw.rfind(item["original"])
        )
    ]
