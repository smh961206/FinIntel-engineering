"""只读核对本次校对产物和原始输入，不以当前版本替换历史正文。"""

from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from finintel.db.models import Document, DocumentVersion, Task, TranscriptSegment, VersionInput
from finintel.runtime.models import TaskCorrectionEdit, TaskCorrectionVersions, TaskResultDetail
from finintel.transcription.correction_evidence import TranscriptCorrectionEdit, edits_reproduce


def _legacy_edits(value: list[object]) -> list[TaskCorrectionEdit] | None:
    edits = []
    for item in value:
        fields = item if isinstance(item, dict) else {}
        original, replacement, reason = (
            fields.get(key) for key in ("original", "replacement", "reason")
        )
        if (
            not isinstance(original, str)
            or not isinstance(replacement, str)
            or not isinstance(reason, str)
        ):
            return None
        edits.append(TaskCorrectionEdit(original=original, replacement=replacement, reason=reason))
    return edits


def correction_edits(value: object, source: str, text: str) -> list[TaskCorrectionEdit] | None:
    if not isinstance(value, list) or len(value) > 200:
        return None
    if not any(isinstance(item, dict) and ("start" in item or "end" in item) for item in value):
        # 历史记录只保留词对和理由，不能按词面猜测原文位置。
        return _legacy_edits(value)
    try:
        edits = [TranscriptCorrectionEdit.model_validate(item) for item in value]
    except ValidationError:
        return None
    if not edits_reproduce(source, text, edits):
        return None
    return [
        TaskCorrectionEdit(
            original=e.original,
            replacement=e.replacement,
            reason=e.reason,
            start=e.start,
            end=e.end,
        )
        for e in sorted(edits, key=lambda e: e.start)
    ]


async def read_correction_result(
    db: AsyncSession,
    task: Task,
    key: UUID,
    text: str,
    spec: dict[str, object],
    segment: TranscriptSegment | None,
) -> TaskResultDetail:
    head = aliased(DocumentVersion)
    version = DocumentVersion
    revision, current, origin, current_revision, payload, line_id, raw_doc, line_content = (
        await db.execute(
            select(
                version.revision,
                head.id,
                head.origin,
                head.revision,
                version.payload["segment"],
                TranscriptSegment.id,
                TranscriptSegment.raw_document_id,
                TranscriptSegment.content_id,
            )
            .join(Document, Document.id == version.document_id)
            .outerjoin(
                head,
                and_(
                    head.id == Document.current_version_id, head.document_id == version.document_id
                ),
            )
            .outerjoin(TranscriptSegment, TranscriptSegment.corrected_document_id == Document.id)
            .where(version.id == key)
        )
    ).one()
    status = TaskCorrectionVersions(
        result_revision=revision, source_id=None, source_revision=None, result_status="unknown"
    )
    if current == key:
        status.result_status = "current"
    elif current_revision is not None and current_revision > revision:
        status.result_status = "human" if origin == "human" else "newer"

    # 先核验全部 raw_asr 边唯一，避免过滤掉一条错场边后把另一条误认成唯一输入。
    rows = (
        await db.execute(
            select(
                version.id,
                version.revision,
                version.body,
                version.schema_version,
                Document.id,
                Document.content_id,
                Document.kind,
            )
            .join(VersionInput, VersionInput.input_version_id == version.id)
            .join(Document, Document.id == version.document_id)
            .where(VersionInput.version_id == key, VersionInput.role == "raw_asr")
            .limit(2)
        )
    ).all()
    source = None
    data = payload if isinstance(payload, dict) else {}
    if len(rows) == 1:
        raw_id, raw_revision, body, schema, doc, content, kind = rows[0]
        if (
            content == task.content_id
            and kind == "raw_asr"
            and schema == "raw_asr.v1"
            and (line_id is None or (doc == raw_doc and line_content == content))
            and (segment is None or line_id == segment.id)
            and spec.get("raw_version_id", str(raw_id)) == str(raw_id)
            and (
                "segment_ref" not in data
                or (line_id is not None and data["segment_ref"] == str(line_id))
            )
        ):
            source = body
            status.source_id = raw_id
            status.source_revision = raw_revision
    edits = (
        correction_edits(data.get("edits"), source, text)
        if (data.get("corrected_text", text) == text and source is not None)
        else None
    )
    return TaskResultDetail(
        version_id=key, text=text, source_text=source, edits=edits, correction_versions=status
    )
