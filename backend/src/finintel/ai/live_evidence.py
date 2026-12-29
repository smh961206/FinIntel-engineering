"""直播阅读的窄规则。只报告需要重新核对的字段，不推测证券、金额或交易。"""

import re
from collections.abc import Iterator, Mapping
from typing import Any

from finintel.ai.models import PromptEnvelope
from finintel.ai.upstream_evidence import window_issues
from finintel.summary_numbers import TOKEN, numbers

EVIDENCE_POLICY = "live-evidence-v1"
CONTINUITY_POLICY = "reading-continuity-v1"

# 只匹配明确动作，不能以同窗出现“买”字（如买书）为买入建议的依据。
_NEGATIVE = r"(?:不宜|不应|不能|不要|不建议|不可|不再|不会|不|别)"
_POSITIVE = r"(?<![不没未非])(?<!不能)(?<!不应)(?:可以|建议|应该|应当|值得|可考虑)"
_ACTION = re.compile(
    rf"{_NEGATIVE}(?P<avoid>买入|卖出|[买卖](?=$|[。！；，])|加仓|减仓|加杠杆)"
    rf"|{_POSITIVE}(?P<urge>买入|卖出|买|卖|加仓|减仓|加杠杆)"
    r"|(?:博主|主播)(?:表示|称|说|回答|答复|答|透露|自述)?(?:自己|本人)?"
    r"(?:已经|刚刚|刚|已|刚才)?(?P<done>买入|卖出|买了|卖了|加仓|减仓|清仓|持有)"
)
_BOOK = re.compile(r"(?:[^，。！？；、\n]{0,5}书|第[一二三四五六七八九十\d]+版)")
_OTHER = re.compile(
    r"被问|网友(?:说|称|提|问|留言)|有人问|观众(?:说|称|提|问)|留言|粉丝(?:说|称|提|问)|评论区|假如|假设|如果|比如|模拟|到时候|你又会|你会说"
)
_DIRECT = re.compile(r"(?<![问说])(?:我本人|我自己|我)(?:已经|刚刚|刚|已|刚才)?$")
_AMBIGUOUS_AMOUNT = re.compile(
    r"[零〇一二两三四五六七八九十百千万亿\d]+亿[.．点][零〇一二两三四五六七八九\d]+亿"
)
_UNIT = re.compile(r"(?:个?百分点|个?基点|万亿元|亿元|万元|美元|港元|[%％])(?:[，。！？；、\s]|$)")


def broken_sentences(
    payload: Mapping[str, Any], chosen: list[str], *, spoken: bool = False
) -> list[str]:
    """读取同一冻结窗口的局部上下文。必断点、空片和不连续的邻居不拼接。"""
    segments = {
        row["sequence_no"]: row["text"]
        for row in payload.get("segments", [])
        if isinstance(row, dict)
        and isinstance(row.get("text"), str)
        and isinstance(row.get("sequence_no"), int)
    }
    bad = []
    selected = set(chosen)
    for item in payload.get("candidates", []):
        if not isinstance(item, dict) or item.get("required"):
            continue
        ref = item.get("boundary_ref")
        if not isinstance(ref, str) or ref not in selected:
            continue
        match = re.fullmatch(r"s(\d{1,18}):\d+", ref)
        if not match:
            continue
        before = str(item.get("before", "")).strip()
        if not before.endswith("。"):
            continue
        left = before[:-1].rstrip()
        right = str(item.get("after", "")).strip() or segments.get(int(match[1]) + 1, "").lstrip()
        if not right:
            continue
        if (
            (re.search(r"[\d零一二三四五六七八九十百千万亿]$", left) and _UNIT.match(right))
            or (
                spoken
                and re.search(r"[\d零一二两三四五六七八九十百千]+$", left)
                and re.match(
                    r"(?:万|亿)(?:[零〇一二两三四五六七八九十百千\d]+(?:亿|万|元)|[.．点]\d+元)",
                    right,
                )
            )
            or (
                spoken
                and left.endswith(("你又会", "你会说", "他会问", "有人问", "有人留言"))
                and right.startswith(("我刚", "我已", "老师", "为什么", "请问"))
            )
            or (
                re.search(r"(?:如果|假如|只要|除非)[^。！？；，]+$", left)
                and re.match(r"(?:那就|那么|就|才|否则)", right)
            )
            or (
                left.endswith(("有网友问", "有观众问", "评论区有人说", "他会说", "你会说"))
                and right.startswith(("“", "「", "『"))
            )
            or (
                left.endswith(("我说的不是", "并不意味着", "并不代表", "并非建议"))
                and re.search(r"而是|买入|卖出|加仓|减仓", right[:18])
            )
        ):
            bad.append(ref)
    return bad


def _unsupported_action(text: str, source: str) -> bool:
    for claim in _ACTION.finditer(text):
        # 展示疑问、他人原话、免责声明及否认建议不视作肯定交易。
        prefix = re.split(r"[。！？；]", text[: claim.start()])[-1]
        suffix = text[claim.end() :]
        if (
            (not claim["done"] and _OTHER.search(prefix.split("博主")[-1]))
            or prefix.endswith(("并非", "并不", "不是", "是否", "否认"))
            or suffix.startswith(("书", "本书", "一本书", "家", "方", "卖", "点", "？", "?"))
        ):
            continue
        verb = claim["avoid"] or claim["urge"] or claim["done"]
        stem = verb[0] if verb.startswith(("买", "卖")) else verb
        if stem in ("买", "卖") and _BOOK.match(suffix):
            continue
        if claim["done"]:
            # 只接受有直接第一人称证据的成交或持有。模拟发言即使有“我”也不能作证。
            if not any(
                _DIRECT.search(source[max(0, m.start() - 12) : m.start()])
                and not _OTHER.search(source[max(0, m.start() - 48) : m.start()])
                and not source[m.end() :].startswith(("吗", "么", "？", "?"))
                and not _BOOK.match(source[m.end() : m.end() + 8])
                for m in re.finditer({"买": "买[了入]", "卖": "卖[了出]"}.get(stem, stem), source)
            ):
                return True
            continue
        if claim["avoid"] and stem == "加杠杆" and re.search(r"杠杆(?:都|也)?不加", source):
            continue
        polarity = _NEGATIVE if claim["avoid"] else _POSITIVE
        # “不要买”和“不要买入”可互证。疑问、条件及书籍买卖不支持无条件建议。
        action = {"买": "买入?", "卖": "卖出?"}.get(stem, stem)
        if not any(
            not _OTHER.search(
                re.split(r"[。！？；]", source[max(0, m.start() - 36) : m.start()])[-1]
            )
            and not source[m.end() :].startswith(("吗", "么", "？", "?", "卖"))
            and not _BOOK.match(source[m.end() : m.end() + 8])
            for m in re.finditer(polarity + action, source)
        ):
            return True
    return False


def _timeline_numbers(text: str) -> set[str]:
    # 口语日期的“号”和“日”可互换。保留日期的精度、代码前导零和金额量级。
    text = re.sub(r"(\d{1,2})月(\d{1,2})号", r"\1月\2日", text)
    return {
        token.removesuffix("年") if re.fullmatch(r"(?:19|20)\d{2}年", token) else token
        for token in numbers(text)
    }


_DIRECTION = re.compile(r"(上涨|下跌|上升|下降|涨|跌|净流入|净流出)(?:了|约|达|为)?[ \t]*$")
_OPPOSITE = {"涨": "跌", "跌": "涨", "升": "降", "降": "升", "入": "出", "出": "入"}


def _directions(text: str) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for token in TOKEN.finditer(text):
        if token.lastgroup != "value":
            continue
        prefix = text[max(0, token.start() - 12) : token.start()]
        match = _DIRECTION.search(prefix)
        if match and not prefix[: match.start()].endswith(("不", "没", "没有", "未", "不是")):
            result.setdefault(token[0].replace("％", "%"), set()).add(match[1][-1])
    return result


def _reversed_direction(text: str, source: str) -> bool:
    # 同值出现两种方向时交给人工核对，不能据同一个数字推断主体相同。
    claims = _directions(text)
    if not claims:
        return False
    known = _directions(source)
    return any(
        known.get(value) == {_OPPOSITE[direction]}
        for value, directions in claims.items()
        for direction in directions
    )


def evidence_issues(
    code: str, output: dict[str, Any], envelope: PromptEnvelope, *, strict_window: bool = False
) -> Iterator[tuple[str, str, str]]:
    """正式模型轮次和提示词回放共用，不对历史成稿和本地摘录重跑。"""
    payload = envelope.payload
    fields: list[tuple[str, str, list[str]]] = []
    if code == "PT-003":
        rows = payload.get("new_segments")
        if not isinstance(rows, list):
            return
        sources = {
            row["anchor_refs"][0]: row["text"]
            for row in rows
            if isinstance(row, dict)
            and isinstance(row.get("text"), str)
            and isinstance(row.get("anchor_refs"), list)
            and len(row["anchor_refs"]) == 1
            and isinstance(row["anchor_refs"][0], str)
        }
        for i, op in enumerate(output["operations"]):
            if op["op"] != "APPEND":
                continue
            entry = op["entry"]
            refs = entry["anchor_refs"]
            path = f"operations.{i}.entry"
            if refs != list(sources):
                yield "timeline_order", path, "按 new_segments 原顺序逐条引用本次全部锚点。"
                continue
            if len(entry["heading"].strip()) > 15 or re.search(r"…|\.{3}", entry["heading"]):
                yield "timeline_heading", path, "重写为最多15个字符的完整短标题，不用省略号。"
            fields.extend((f"{path}.{k}", entry[k], refs) for k in ("heading", "summary"))
    else:
        rows = payload.get("final_transcript")
        if not isinstance(rows, list):
            return
        sources = {
            row["ref"]: row["text"]
            for row in rows
            if isinstance(row, dict)
            and isinstance(row.get("ref"), str)
            and isinstance(row.get("text"), str)
        }
        fields.append(("brief", output["brief"], output["brief_anchor_refs"]))
        cited = set()
        for i, section in enumerate(output["sections"]):
            refs = section["anchor_refs"]
            cited.update(refs)
            fields.extend((f"sections.{i}.{k}", section[k], refs) for k in ("heading", "text"))
        fields.append(("title", output["title"], [ref for ref in sources if ref in cited]))
    for path, text, refs in fields:
        if not refs or any(ref not in sources for ref in refs):
            yield "live_source", path, "缺少本段对应的采用稿。"
            continue
        source = "\n".join(sources[ref] for ref in refs)
        if strict_window and code == "PT-003":
            for issue, hint in window_issues(text, source):
                yield issue, path, hint
        if _AMBIGUOUS_AMOUNT.search(text) or (
            code == "PT-003" and _timeline_numbers(text) - _timeline_numbers(source)
        ):
            hint = "核对本段采用稿中的数字、单位和量级，不能确认时省略数值。"
            if strict_window and code == "PT-003":
                hint += (
                    "本次修复直接去掉不明总额、占比和利率，不自行换算、取整或补百分号。"
                    "保留方向、主体、条件和明确分项。"
                )
            yield "live_number", path, hint
        if _reversed_direction(text, source):
            yield (
                "live_direction",
                path,
                "同一数值的涨跌或资金方向与引用相反。核对对象、方向和时间。",
            )
        if _unsupported_action(text, source):
            yield (
                "live_trade",
                path,
                "交易方向或本人操作缺少直接依据。区分模拟对话、否定与真实发言，仅概述有依据的议题。",
            )
