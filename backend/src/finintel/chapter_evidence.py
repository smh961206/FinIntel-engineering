"""PT-010 展示、自动汇编和人工复用共用的分章凭据校验。"""

import re
from uuid import UUID

from finintel.db.models import Task


def _mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _plain(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _uuid_text(value: object) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def page_source(step: dict[str, object], digest: object, expected: str | None = None) -> str | None:
    """空字符串表示模型页，None 表示缺少可用的分章凭据。"""
    if not _plain(digest) or step.get("digest") != digest:
        return None
    output = _mapping(step.get("output"))
    sections = output.get("sections")
    if not isinstance(sections, list) or not sections:
        return None
    refs: set[str] = set()
    for item in sections:
        row = _mapping(item)
        anchors = row.get("anchor_refs")
        if not (
            _plain(row.get("text"))
            and isinstance(anchors, list)
            and anchors
            and all(_uuid_text(a) for a in anchors)
        ):
            return None
        refs.update(anchors)
    if expected is not None:
        from finintel.ai.resources import canonical_sha256

        if canonical_sha256(sorted(refs)) != expected:
            return None
    brief = output.get("brief_anchor_refs")
    if brief is not None and not (
        isinstance(brief, list) and brief and all(isinstance(a, str) and a in refs for a in brief)
    ):
        return None
    run = _uuid_text(step.get("run_id"))
    if "local_anchor_refs" in step or "model_failure" in step or (run and step.get("local")):
        local = step.get("local_anchor_refs")
        if not (
            run
            and step.get("local") is True
            and step.get("model_failure") == "uncited_chapter_anchors"
            and isinstance(local, list)
            and local
            and all(isinstance(a, str) and a in refs for a in local)
            and len(set(local)) == len(local)
        ):
            return None
        # 补引只追加独立的原文小节。标记与实际小节冲突时不能报成整页本地。
        local_refs = set(local)
        found: set[str] = set()
        for section in sections:
            anchors = set(section["anchor_refs"])
            if anchors & local_refs:
                if section.get("heading") != "逐字稿原文" or not anchors <= local_refs:
                    return None
                found.update(anchors)
            elif found:
                return None
        if found != local_refs:
            return None
        return "本地摘录" if local_refs == refs else "本地补引"
    if step.get("local") is True and not step.get("run_id"):
        return "本地摘录"
    return "" if run else None


def chapter_hashes(plan: object, digest: object) -> list[str] | None:
    data = _mapping(plan)
    hashes = data.get("anchor_hashes")
    if (
        not _plain(digest)
        or data.get("digest") != digest
        or not isinstance(hashes, list)
        or not hashes
        or type(data.get("page_count")) is not int
        or data.get("page_count") != len(hashes)
        or not all(isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h) for h in hashes)
        or len(set(hashes)) != len(hashes)
    ):
        return None
    return hashes


def chapter_origin_matches(task: Task) -> bool:
    spec = _mapping(task.input_manifest.get("semantic_inputs"))
    source = spec.get("recovered_from_task_id")
    result = task.result_manifest
    if source is None:
        return result.get("source_task_id") is None
    return (
        _uuid_text(source)
        and source != str(task.id)
        and source == result.get("source_task_id")
        and task.input_manifest.get("external_side_effects") is False
        and not result.get("run_ids")
    )
