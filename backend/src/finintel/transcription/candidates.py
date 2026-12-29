"""候选校对的词库召回和保守、可重放的 Python 晋升规则。"""

import re
from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

_NUMERIC = re.compile(r"[0-9０-９a-zA-Z%％\-+亿万千百十零一二三四五六七八九]")
_SEMANTIC = re.compile(
    r"买|卖|加仓|减仓|清仓|建仓|持仓|空仓|满仓|做多|做空|看多|看空|"
    r"若|如果|假设|只要|只有|除非|可能|或许|一定|必须|可以|建议|应该|已经|将要|"
    r"博主|观众|网友|本人|我|你|他|她|"
    r"涨跌|上涨|下跌|升降|增加|减少|超过|低于|高于|不要|不会|没有|未|不|没|无|否|"
    r"涨|跌|升|降|亏|盈|增|减|小时|分钟|日期|百分点|美元|港币|人民币|元|股|手|吨|倍|点"
)


TermText = Annotated[str, Field(min_length=1, max_length=128)]


class Term(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    term: str = Field(min_length=1, max_length=128)
    cues: tuple[TermText, ...] = Field(default=(), max_length=64)
    approved_aliases: tuple[TermText, ...] = Field(default=(), max_length=20)


def load_seed(path: Path) -> tuple[Term, ...]:
    data = yaml.safe_load(path.read_text())
    if data["version"] != 1:
        raise ValueError("校对词库种子版本不支持")
    return tuple(Term.model_validate(item) for item in data["terms"])


def merge_terms(terms: tuple[Term, ...]) -> tuple[Term, ...]:
    by_term: dict[str, Term] = {}
    for item in terms:
        previous = by_term.get(item.term)
        if previous is None:
            by_term[item.term] = item
        else:
            by_term[item.term] = Term(
                term=item.term,
                cues=tuple(dict.fromkeys((*previous.cues, *item.cues)))[:64],
                approved_aliases=tuple(
                    dict.fromkeys((*previous.approved_aliases, *item.approved_aliases))
                )[:20],
            )
    return tuple(by_term.values())


def relevant_terms(
    raw: str,
    neighbors: dict[str, str],
    global_terms: tuple[Term, ...],
    creator_terms: tuple[Term, ...],
) -> tuple[tuple[Term, ...], tuple[Term, ...], dict[str, str]]:
    nearby = "\n".join(neighbors.values())

    def select(terms: tuple[Term, ...], limit: int) -> tuple[Term, ...]:
        ranked = []
        for item in merge_terms(terms):
            cues = {item.term, *item.cues, *item.approved_aliases} - {""}
            score = sum(3 * int(cue in raw) + int(cue in nearby) for cue in cues)
            if score:
                # 目标片里明确出现的别名优先于邻文话题，避免候选上限挤掉可验证词对。
                hit = any(alias in raw for alias in item.approved_aliases)
                ranked.append((not hit, -score, item.term, item))
        ranked.sort(key=lambda row: row[:3])
        return tuple(row[3] for row in ranked[:limit])

    selected = select(global_terms, 6)
    personal = select(creator_terms, 4)
    pairs: dict[str, set[str]] = {}
    for entry in (*global_terms, *creator_terms):
        for alias in entry.approved_aliases:
            pairs.setdefault(alias, set()).add(entry.term)
    visible = {item.term for item in (*selected, *personal)}
    canonical = {item.term for item in (*global_terms, *creator_terms)}
    eligible = {
        alias: next(iter(targets))
        for alias, targets in pairs.items()
        if len(targets) == 1 and next(iter(targets)) in visible and alias not in canonical
    }
    return selected, personal, eligible


def preserves_meaning(original: str, replacement: str) -> bool:
    """校对只改术语，不得经由词对改变动作、条件、发言人和数值语义。"""
    return _SEMANTIC.findall(original) == _SEMANTIC.findall(replacement)


def apply_proposals(
    segment_ref: str,
    raw: str,
    output: dict[str, Any],
    approved: dict[str, str],
    neighbors: dict[str, str],
) -> dict[str, Any]:
    if output["segment_ref"] != segment_ref or not raw.strip():
        raise ValueError("校对候选与原稿不符")
    proposed = output["proposals"]
    edits: list[dict[str, Any]] = []
    uncertain: list[dict[str, Any]] = []
    for proposal in proposed:
        original = proposal["original"]
        replacement = proposal["replacement"]
        start = raw.find(original)
        end = start + len(original)
        valid = (
            start >= 0
            and raw.find(original, start + 1) < 0
            and not proposal["uncertain"]
            and original != replacement
            and approved.get(original) == replacement
            and _NUMERIC.search(original) is None
            and _NUMERIC.search(replacement) is None
            and preserves_meaning(original, replacement)
            and preserves_meaning(raw, raw[:start] + replacement + raw[end:])
        )
        overlaps = any(
            other is not proposal
            and other["original"] in raw
            and raw.find(other["original"]) < end
            and raw.find(other["original"]) + len(other["original"]) > start
            for other in proposed
        )
        if not valid or overlaps:
            uncertain.append(
                {
                    "text": original,
                    "reason": "未满足自动采纳条件：" + proposal["reason"],
                    "candidates": [replacement],
                }
            )
            continue
        edits.append(
            {
                "start": start,
                "end": end,
                "original": original,
                "replacement": replacement,
                "reason": proposal["reason"],
                "kind": "term",
            }
        )
    corrected = raw
    for edit in sorted(edits, key=lambda item: item["start"], reverse=True):
        corrected = corrected[: edit["start"]] + edit["replacement"] + corrected[edit["end"] :]

    # 相邻边界新增重复时整组暂缓；已有口语重复保留。
    def repeated(left: str, right: str) -> set[str]:
        return {
            right[:n]
            for n in range(2, min(len(left), len(right), 128) + 1)
            if left.endswith(right[:n])
        }

    previous, following = neighbors.get("previous", ""), neighbors.get("next", "")
    changed = not preserves_meaning(raw, corrected)
    if (
        changed
        or repeated(previous, corrected) - repeated(previous, raw)
        or repeated(corrected, following) - repeated(raw, following)
    ):
        uncertain.extend(
            {
                "text": edit["original"],
                "reason": "合并修改改变原意" if changed else "可能新增跨分片重复",
                "candidates": [edit["replacement"]],
            }
            for edit in edits
        )
        edits = []
        corrected = raw
    return {
        "segment_ref": segment_ref,
        "corrected_text": corrected,
        "edits": edits,
        "uncertain_terms": uncertain,
    }
