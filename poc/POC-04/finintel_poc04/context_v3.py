"""单片候选的上下文选择、宿主复核分级与同样本离线准备。"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from finintel_poc04.correction import ROOT, Term, preview, schema_v2, sha
from finintel_poc04.listening import load_clips

FIXTURES = ROOT / "fixtures/correction-v3"
STEP = 480000


@dataclass(frozen=True)
class Segment:
    creator: str
    source: str
    start: int
    text: str


def enrich(
    target: Segment,
    segments: list[Segment],
    finance: dict[str, list[str]],
    creators: dict[str, list[str]],
) -> dict[str, Any]:
    context = {}
    for item in segments:
        if (item.creator, item.source) != (target.creator, target.source):
            continue
        delta = item.start - target.start
        if abs(delta) != STEP:
            continue
        side = "previous" if delta < 0 else "next"
        if side in context:
            raise ValueError("同一位置存在多个相邻片段")
        context[side] = item.text[-300:] if delta < 0 else item.text[:300]
    nearby = "\n".join(context.values())
    ranked = []
    for term, cues in finance.items():
        tokens = [term, *cues]
        score = sum(3 * int(t in target.text) + int(t in nearby) for t in set(tokens))
        if score:
            ranked.append((-score, term))
    return dict(
        context=context,
        glossary=[dict(term=t, aliases=[]) for _, t in sorted(ranked)[:6]],
        creator_context=dict(terms=creators.get(target.creator, [])[:4]),
    )


class ReviewedPair(BaseModel):
    """仅由宿主提供当前审核快照，绑定片段及原稿版本。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    review_ref: Term
    segment_ref: Term
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    original: Term
    replacement: Term
    revoked: bool = False


def assess(
    ref: str,
    raw: str,
    source_hash: str,
    response: dict[str, Any],
    extra: dict[str, Any],
    reviews: tuple[ReviewedPair, ...] = (),
) -> dict[str, Any]:
    """词库提示不能授予采纳权限。模型只提供候选，宿主控制分级。"""
    context = "\n".join(extra["context"].values())
    terms = {t["term"] for t in extra["glossary"]} | set(extra["creator_context"]["terms"])

    def evidence(word: str) -> bool:
        return word in terms or word in context

    scoped = [r for r in reviews if (r.segment_ref, r.source_sha256) == (ref, source_hash)]
    targets: dict[str, set[str]] = {}
    for r in scoped:
        targets.setdefault(r.original, set()).add(r.replacement)
    trusted = {
        (r.original, r.replacement): r.review_ref
        for r in scoped
        if len(targets[r.original]) == 1 and evidence(r.replacement) and not r.revoked
    }
    for r in scoped:
        if r.revoked:
            trusted.pop((r.original, r.replacement), None)

    result = preview(
        ref,
        raw,
        source_hash,
        response,
        neighbors=extra["context"],
        trusted_pairs=frozenset(trusted),
    )
    result["applied_reviews"] = [
        trusted[e["original"], e["replacement"]] for e in result["preview"]["segments"][0]["edits"]
    ]
    for item in result["review"]:
        flags = set(item["reasons"])
        word = item["proposal"]["replacement"]
        if flags & {"not_found", "unchanged"}:
            tier = "invalid"
        elif flags & {"protected", "ambiguous", "overlap", "previous_duplicate", "next_duplicate"}:
            tier = "hold"
        elif evidence(word):
            tier = "supported_review"
        else:
            tier = "review"
        item["tier"] = tier
    return result


def resources() -> tuple[dict[str, Any], dict[str, list[str]]]:
    manifest = json.loads((FIXTURES / "manifest.json").read_text())
    for name, h in manifest["sha256"].items():
        if sha((FIXTURES / name).read_text()) != h:
            raise ValueError("试验配置哈希不匹配")
    if json.loads((FIXTURES / manifest["output_schema"]).read_text()) != schema_v2():
        raise ValueError("候选输出契约已变化")
    return manifest, json.loads((FIXTURES / "glossary.json").read_text())


def prepare(root: Path) -> list[dict[str, Any]]:
    _, finance = resources()
    folder = root / "correction-01"
    old = folder / "poc04-correction-v2-20261217-01"
    users = json.loads((old / "config.json").read_text())["inputs"]
    evidence = (
        ROOT.parents[1] / "docs/development/poc/POC-04/evidence/correction-v2-20261217-01.json"
    )
    calls = json.loads(evidence.read_text())["calls"]
    profiles = json.loads((folder / "creator-terms-v3.json").read_text())
    clips = load_clips(root)
    sources = {}
    for batch in range(1, 4):
        data = json.loads((root / f"real-{batch:02}" / "manifest.json").read_text())
        for row in data["audio"]:
            sources[f"real-{batch:02}/" + row["file"]] = row
    segments = {}
    for clip in clips:
        row = sources[clip.path]
        group = clip.key.split("-")[0]
        segments[clip.result.text] = Segment(
            group, str(row.get("source", 1)), row["start_sample"], clip.result.text
        )
    if len(segments) != 60 or len(users) != 12:
        raise ValueError("样本数量异常或原文无法唯一匹配")
    result = []
    for user, call in zip(users, calls, strict=True):
        if sha(user) != call["input_hash"]:
            raise ValueError("V2 输入版本不符")
        (raw,) = json.loads(user)["payload"]["segments"]
        if raw["segment_ref"] != call["key"]:
            raise ValueError("V2 引用不符")
        target = segments[raw["raw_text"]]
        result.append(
            dict(segment=raw, **enrich(target, list(segments.values()), finance, profiles))
        )
    return result
