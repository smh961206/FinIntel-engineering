"""ADR-331。仅以本批完整、已发布的四场时间轴为整场分章依据。"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.resources import canonical_sha256
from finintel.db.models import Task
from finintel.quality_batch import check_quality_batch
from finintel.summary_focus import candidates
from finintel.summary_numbers import numbers, unsupported_fields

from .coverage import Coverage, Line
from .delta import Entry
from .final_store import current_timeline
from .persistence import _baseline
from .quality_windows import _completed, partition
from .summary_tasks import chapter_excerpt

type Output = dict[str, Any]

# 本次审核固定旧报告，不允许更新后的报告参与下一轮生成。
BASES = {
    UUID("697109fc-55e0-4ec5-b614-9951675a2ceb"): UUID("21a8c3df-c42c-4d6c-bfac-b944fe8ad5b2"),
    UUID("747c087f-2fcd-453d-a248-8a53de5fe85c"): UUID("2f573f44-8dbc-4c1b-981c-69d41f669f97"),
    UUID("43c0548f-8b9e-49ce-baac-6be31e3c2aa6"): UUID("44985c94-5c80-4f76-a468-5d193bfd36b4"),
    UUID("9b49fdcc-5796-4bb4-858b-62bb9747cd83"): UUID("1716cca6-1a08-4f4b-93bd-65c99469d5c2"),
}
FAILED_PAGE = UUID("4b33701c-e6e4-4907-8667-ecfa35709ad5")
NOTE = "章节取自本次已核验的时间轴，逐字稿摘录保留原文标识。"
EXCERPT_NOTE = "标为逐字稿摘录的章节引用采用稿原文，未作主题归纳。"


@dataclass(frozen=True)
class Outline:
    version: UUID
    chapters: tuple[Output, ...]
    navigation: tuple[Output, ...]

    def identity(self) -> dict[str, str]:
        return {
            "quality_timeline": str(self.version),
            "quality_outline_hash": canonical_sha256([self.chapters, self.navigation]),
        }


def _chapter(entry: Entry, lines: tuple[Line, ...], excerpt: bool) -> Output:
    refs = list(map(str, entry.anchors))
    part = {
        "heading": entry.heading,
        "text": entry.summary,
        "anchor_refs": refs,
        "kind": "creator_statement",
        "evidence_refs": [],
    }
    output: Output = {
        "title": entry.heading,
        "brief": entry.summary,
        "brief_anchor_refs": refs,
        "brief_evidence_refs": [],
        "sections": [part],
        "limitations": [NOTE],
    }
    sources = {str(line.anchor_id): numbers(line.text) for line in lines}
    if (
        excerpt
        or len(entry.summary) > 4000
        or len(entry.heading) > 160
        or unsupported_fields(output, sources)
    ):
        local = chapter_excerpt(lines)
        local["limitations"] = [NOTE, EXCERPT_NOTE]
        return local
    return output


def organize(
    coverage: Coverage, version: UUID, entries: tuple[Entry, ...], tasks: list[Task]
) -> Outline:
    groups = partition(coverage)
    if not tasks or len(tasks) != len(groups) or len(entries) != len(groups):
        raise ValueError("本批时间轴缺窗")
    digest = canonical_sha256(coverage.model_dump(mode="json"))
    steps = []
    navigation = []
    start = 0
    for page, (entry, group, task) in enumerate(zip(entries, groups, tasks, strict=True)):
        result = task.result_manifest
        original = result["entry"]
        spec = task.input_manifest["semantic_inputs"]
        if (
            task.input_manifest["quality_batch"] != tasks[0].input_manifest["quality_batch"]
            or spec.get("quality_batch") != task.input_manifest["quality_batch"]
            or spec["coverage_hash"] != digest
            or spec["page"] != page
            or spec["pages"] != len(groups)
            or entry.anchors != group
            or entry.state != "closed"
            or original["anchor_refs"] != list(map(str, group))
            or original["state"] != entry.state
            or (original["heading"], original["summary"]) != (entry.heading, entry.summary)
            or not entry.heading.strip()
            or not entry.summary.strip()
        ):
            raise ValueError("时间轴分章与本批原文或已验窗口不符")
        lines = coverage.lines[start : start + len(group)]
        start += len(group)
        chapter = _chapter(entry, lines, result.get("timeline_warning") == "QUALITY_WINDOW_EXCERPT")
        steps.append(chapter)
        # 导航不把整窗几十个锚点挤进概览。只取一段逐字原文及相邻语境，完整章节另存。
        center = next(candidates([line.text for line in lines]))
        selected = lines[max(0, center - 1) : center + 2]
        navigation.append(
            {
                "title": chapter["title"],
                "brief": "\n".join(line.text for line in selected),
                "brief_anchor_refs": [str(line.anchor_id) for line in selected],
                "limitations": chapter["limitations"],
            }
        )
    return Outline(version, tuple(steps), tuple(navigation))


async def verified_outline(db: AsyncSession, coverage: Coverage, base: UUID | None) -> Outline:
    content = coverage.content_id
    head = await current_timeline(db, content)
    steps, failed = await _completed(db, content, None)
    if (
        coverage.session_id not in BASES
        or BASES[coverage.session_id] != base
        or not head
        or head.origin != "ai"
        or head.schema_version != "timeline-live-v1"
        or head.payload.get("simulated") is not False
        or not steps
        or failed
        or steps[-1].result_manifest.get("result_version_ids") != [str(head.id)]
        or steps[-1].input_manifest["quality_batch"]["base_version_id"]
        != str(head.parent_version_id)
        or head.payload.get("corrected_versions")
        != {
            str(line.anchor_id): str(line.corrected_version_id)
            for line in coverage.lines
            if line.corrected_version_id
        }
    ):
        raise ValueError("时间轴不是本批当前已发布版本")
    await check_quality_batch(db, steps[-1].input_manifest["quality_batch"], "PT-003", content)
    return organize(coverage, head.id, await _baseline(db, head), steps)
