"""只给能用当前来源证明的异常开放录像定位，不从窗口序号推算时间。"""

from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import LiveSession, MediaSegment, RecordingRun
from finintel.live_health import StageHealth, _mapping, _number, _offset
from finintel.transcription.reading_layout import (
    WINDOW_SIZE,
    SourceLine,
    input_digest,
    target_lines,
)
from finintel.transcription.reading_query import line_query


async def verify_issues(
    db: AsyncSession, content: UUID, health: list[StageHealth], manifests: dict[UUID, Any]
) -> None:
    issues = [(row.kind, item) for row in health for item in row.issues]
    if not issues:
        return
    media: dict[str, tuple[str, int, int, int] | None] = {}
    if any(kind == "live_segment.asr" for kind, _ in issues):
        m = MediaSegment
        audio = await db.execute(
            select(m.artifact_id, m.run_id, m.sequence_no, m.start_ms, m.end_ms)
            .join(RecordingRun, RecordingRun.id == m.run_id)
            .join(LiveSession, LiveSession.id == RecordingRun.session_id)
            .where(LiveSession.content_id == content, m.track == "audio")
        )
        for artifact, run, seq, start, end in audio:
            identity = str(artifact)
            media[identity] = (str(run), seq, start, end) if identity not in media else None
    lines: dict[UUID, SourceLine] = {}
    if any(kind in ("live_segment.correct", "transcript.reading_layout") for kind, _ in issues):
        for row in (await db.execute(line_query(content))).mappings():
            try:
                line = SourceLine.model_validate(row)
            except ValidationError:
                continue
            lines[line.id] = line
    for kind, issue in issues:
        spec = _mapping(_mapping(manifests.get(issue.task_id)).get("semantic_inputs"))
        issue.scope = None
        issue.start_ms = issue.end_ms = None
        if kind == "live_segment.asr":
            source = _mapping(spec.get("audio"))
            frozen = media.get(str(spec.get("artifact_id")))
            samples = _number(source.get("sample_count"))
            offset = _number(source.get("start_ms"))
            sequence = _number(spec.get("sequence_no"))
            if (
                str(content) == spec.get("content_id")
                and samples
                and offset is not None
                and sequence is not None
                and frozen
                == (
                    source.get("run_id"),
                    _number(source.get("seq")),
                    offset,
                    offset + (samples + 15) // 16,
                )
            ):
                issue.sequence = sequence
                issue.start_ms, issue.end_ms = frozen[2], frozen[3]
                issue.scope = f"分片 #{sequence} · {_offset(frozen[2])}–{_offset(frozen[3])}"
                issue.verified_start = True
        elif kind == "live_segment.correct":
            correction = _mapping(spec.get("correction")) or spec
            try:
                segment = UUID(str(correction.get("segment_id")))
            except ValueError:
                continue
            current = lines.get(segment)
            if (
                current
                and spec.get("content_id") == str(content)
                and str(current.raw_version_id) == correction.get("raw_version_id")
                and str(current.anchor_id) == correction.get("anchor_id")
                and correction.get("base_version_id")
                == (str(current.corrected_version_id) if current.corrected_version_id else None)
            ):
                issue.start_ms, issue.end_ms = current.start_ms, current.end_ms
                issue.scope = (
                    f"第 {current.part_no} 部分 · 分片 #{current.sequence_no} · "
                    f"{_offset(current.start_ms)}–{_offset(current.end_ms)}"
                )
                issue.verified_start = True
        elif kind == "transcript.reading_layout":
            window, part = _number(spec.get("window")), _number(spec.get("part_no"))
            if window is None or not part:
                continue
            issue.scope = f"第 {part} 部分 · 窗口 #{window}"
            frozen_lines = tuple(
                line
                for line in lines.values()
                if line.part_no == part
                and window * WINDOW_SIZE - 1 <= line.sequence_no <= (window + 1) * WINDOW_SIZE
            )
            targets = target_lines(frozen_lines, window)
            if (
                targets
                and str(content) == spec.get("content_id")
                and input_digest(frozen_lines) == spec.get("digest")
            ):
                issue.start_ms, issue.end_ms = targets[0].start_ms, targets[-1].end_ms
                issue.scope += f" · {_offset(issue.start_ms)}–{_offset(issue.end_ms)}"
                issue.verified_start = True
