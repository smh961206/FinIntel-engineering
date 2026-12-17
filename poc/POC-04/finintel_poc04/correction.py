"""PT-002 离线候选预览，原始 ASR 始终只读。"""

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Annotated, Any

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures/correction-v2"
V1 = ROOT.parents[1] / "schemas/ai/transcript-correction.schema.json"
Term = Annotated[str, StringConstraints(min_length=1, max_length=256, pattern=r"\S")]
# 只试验汉字词对。带数字、代码、单位、日期、正负方向或否定语义的修改进入复核。
PROTECTED = re.compile(
    r"[^\u4e00-\u9fff]|[零〇一二三四五六七八九十百千万亿兆两壹贰叁肆伍陆柒捌玖拾佰仟年月日号元块角分点股倍成吨手正负涨跌买卖不没无非未]"
)


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    original: Term
    replacement: Term
    reason: Annotated[str, StringConstraints(min_length=1, max_length=1000, pattern=r"\S")]
    uncertain: bool


class Response(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    segment_ref: Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"\S")]
    proposals: list[Proposal] = Field(max_length=100)


def schema_v2() -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://finintel.local/poc/04/term-proposals/2.0.0",
        **Response.model_json_schema(),
    }


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _boundary_matches(left: str, right: str) -> set[str]:
    def clean(text: str) -> str:
        return re.sub(
            r"[\s，。！？、,.!?；;：:…]+", "", unicodedata.normalize("NFKC", text).casefold()
        )

    a, b = clean(left), clean(right)
    return {
        b[:n]
        for n in range(1, min(len(a), len(b)) + 1)
        if (n > 1 or b[0].isdigit()) and a.endswith(b[:n])
    }


def preview(
    ref: str,
    raw: str,
    source_hash: str,
    response: dict[str, Any],
    *,
    neighbors: dict[str, str] | None = None,
    trusted_pairs: frozenset[tuple[str, str]] = frozenset(),
) -> dict[str, Any]:
    """trusted_pairs 由宿主针对当前片段提供，绝不取自模型输出。"""
    if not raw.strip() or len(raw) > 20000 or sha(raw) != source_hash:
        raise ValueError("原稿为空、过长或版本不符")
    result = Response.model_validate(response)
    if result.segment_ref != ref:
        raise ValueError("片段引用不符")
    spans = []
    flags: list[list[str]] = []
    # 全部候选先定位，防止先到的建议覆盖后续冲突或不确定项。
    for p in result.proposals:
        start = raw.find(p.original)
        end = start + len(p.original)
        spans.append((start, end))
        issues = []
        if start < 0:
            issues.append("not_found")
        elif raw.find(p.original, start + 1) >= 0:
            issues.append("ambiguous")
        if p.uncertain:
            issues.append("uncertain")
        if p.original == p.replacement:
            issues.append("unchanged")
        if PROTECTED.search(p.original) or PROTECTED.search(p.replacement):
            issues.append("protected")
        if (p.original, p.replacement) not in trusted_pairs:
            issues.append("unapproved")
        flags.append(issues)
    for i, (start, end) in enumerate(spans):
        if start < 0 or "ambiguous" in flags[i]:
            continue
        for j, other in enumerate(result.proposals):
            if i == j:
                continue
            # 包括其它候选的所有重复出现位置，即使它本身已被隔离。
            pos = raw.find(other.original, max(0, start - len(other.original) + 1))
            if 0 <= pos < end:
                flags[i].append("overlap")
                break
    # 先检查每个候选（包括因数字等原因已拦截的候选），再检查组合效果。
    context = neighbors or {}
    previous, following = context.get("previous", ""), context.get("next", "")
    before = _boundary_matches(previous, raw) if previous else set()
    after = _boundary_matches(raw, following) if following else set()

    def duplicates(text: str) -> list[str]:
        reasons = []
        if previous and _boundary_matches(previous, text) - before:
            reasons.append("previous_duplicate")
        if following and _boundary_matches(text, following) - after:
            reasons.append("next_duplicate")
        return reasons

    corrected = raw
    for i in sorted(range(len(spans)), key=lambda j: spans[j][0], reverse=True):
        start, end = spans[i]
        if start < 0 or "ambiguous" in flags[i]:
            continue
        replacement = result.proposals[i].replacement
        flags[i].extend(duplicates(raw[:start] + replacement + raw[end:]))
        if not flags[i]:
            corrected = corrected[:start] + replacement + corrected[end:]
    # 多个编辑共同触发重复时，整组交回复核，避免只替换半个词。
    if combined := duplicates(corrected):
        corrected = raw
        for issues in flags:
            if not issues:
                issues.extend(combined)

    edits: list[dict[str, Any]] = []
    pending = []
    for item, (start, end), reasons in zip(result.proposals, spans, flags, strict=True):
        if reasons:
            pending.append({"proposal": item.model_dump(), "reasons": reasons})
        else:
            edits.append(
                dict(
                    start=start,
                    end=end,
                    original=item.original,
                    replacement=item.replacement,
                    reason=item.reason,
                    kind="term",
                )
            )
    edits.sort(key=lambda e: e["start"])
    terms = [
        dict(text=p.original, reason=p.reason, candidates=[p.replacement])
        for p, reasons in zip(result.proposals, flags, strict=True)
        if reasons and "not_found" not in reasons
    ]
    payload = {
        "segments": [
            dict(segment_ref=ref, corrected_text=corrected, edits=edits, uncertain_terms=terms)
        ]
    }
    Draft202012Validator(json.loads(V1.read_text())).validate(payload)
    return {"source_sha256": source_hash, "preview": payload, "review": pending}
