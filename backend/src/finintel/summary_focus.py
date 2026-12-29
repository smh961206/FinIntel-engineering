"""PT-010 概览的查漏线索。只定位冻结采用稿，不从关键词生成观点。"""

import re
from collections.abc import Iterator, Sequence
from itertools import islice, zip_longest
from typing import Any

POLICY = "finance-focus-v1"
TOPICS = {
    "政策": r"稳市|增量政策|存量政策|降准|降息|加息|央行|平准基金|中央汇金|货币政策|财政政策",
    "资金": r"净流[入出]|资金流[入出]|ETF|增持|减持|中长期资金|保险资金|资金面|流动性|成交[量额]",
    "市场": r"市场情绪|投资者.{0,6}情绪|基本面|见底|底部|沪深|上证|恒指|纳指|美股|股指|黄金|板块",
    "风险": r"杠杆|回撤|退市|爆仓|平仓|止损|仓位|满仓|输入性风险|资金成本|风险释放",
    "估值": r"估值|市盈率|市净率|股息|分红|回购|成长股|价值股|银行股|收益率",
    "经营": r"净利润|毛利率|现金流|营收|产能|订单量|业绩预告|同比|环比|每股收益",
}
_PATTERNS = {name: re.compile(pattern, re.I) for name, pattern in TOPICS.items()}
_WEIGHT = re.compile(
    r"\d+(?:\.\d+)?(?:[%％]|亿元|万亿|点|倍)|认为|预计|可能|如果|取决于|更正|纠正|相比|反差"
)


def signals(texts: Sequence[str]) -> dict[str, list[int]]:
    return {
        name: [i for i, text in enumerate(texts) if pattern.search(text)]
        for name, pattern in _PATTERNS.items()
    }


def _spread(indices: list[int], texts: Sequence[str]) -> Iterator[int]:
    # 每个时段先取有判断、条件或数字的句子，反复提及同一主题不能挤掉后半场。
    buckets: dict[int, list[int]] = {}
    for i in indices:
        buckets.setdefault(i * 12 // len(texts), []).append(i)
    for items in buckets.values():
        items.sort(key=lambda i: not _WEIGHT.search(texts[i]))
    for turn in zip_longest(*buckets.values()):
        yield from (i for i in turn if i is not None)


def candidates(texts: Sequence[str]) -> Iterator[int]:
    # 同时给没有命中词表的议题保留跨时段样本，开头和收尾也参与选择。
    lanes = [_spread(indices, texts) for indices in signals(texts).values()]
    # 转折常常另起一句，哪怕句中未重复对象也要带回前后文。
    transitions = re.compile(r"反差|背道而驰|改正|更正|纠正|改变看法|但前提|除非")
    lanes.append(_spread([i for i, text in enumerate(texts) if transitions.search(text)], texts))
    lanes.append(_spread(list(range(len(texts))), texts))
    for turn in zip_longest(*lanes):
        for i in turn:
            if i is not None:
                yield i


def focus_entries(texts: Sequence[str], refs: Sequence[str]) -> list[dict[str, Any]]:
    # 仅重复出现的线索参与核对，限制每组导航长度。单次提及依然可作普通证据。
    return [
        {
            "heading": "核对·" + name,
            "summary": "",
            "state": "closed",
            "anchor_refs": [refs[i] for i in sorted(islice(_spread(indices, texts), 24))],
        }
        for name, indices in signals(texts).items()
        if len({texts[i].strip() for i in indices}) >= 3
    ]


def missing_focus(payload: dict[str, Any], brief: list[str], cited: set[str]) -> bool:
    """仅拦截多主题场的摘要或正文完全未回引重点。标签不代表观点成立。"""
    meta = payload.get("content_meta")
    if not isinstance(meta, dict) or meta.get("focus_policy") != POLICY:
        return False
    count = meta.get("focus_groups")
    if type(count) is not int or not 2 <= count <= len(TOPICS):
        return False
    refs = {
        ref
        for entry in payload["timeline"][-count:]
        if isinstance(entry, dict) and isinstance(entry.get("anchor_refs"), list)
        for ref in entry["anchor_refs"]
        if isinstance(ref, str)
    }
    return bool(refs) and (refs.isdisjoint(brief) or refs.isdisjoint(cited))
