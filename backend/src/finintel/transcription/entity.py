"""合成校对稿上的已知实体提及。只匹配显式样本，不执行模型消歧。"""

import logging
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.resources import canonical_sha256
from finintel.db.models import DocumentVersion, FinancialEntity, Task, VersionEntity
from finintel.runtime.service import TaskDraft, TaskRuntime
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError

from .correction import Correction, _snapshot
from .schedule import CorrectionSample, _match

KIND = "live_segment.classify_entities"
_SIGNATURE = "fixture-mention-v1"
logger = logging.getLogger(__name__)


class EntitySample(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    session_id: UUID
    segment_id: UUID
    raw_version_id: UUID
    corrected_version_id: UUID
    anchor_id: UUID
    entity_ids: tuple[UUID, ...] = Field(min_length=1, max_length=32)

    @field_validator("entity_ids")
    @classmethod
    def unique(cls, ids: tuple[UUID, ...]) -> tuple[UUID, ...]:
        if len(set(ids)) != len(ids):
            raise ValueError("实体重复")
        return tuple(sorted(ids))


async def _source(db: AsyncSession, sample: EntitySample, *, lock: bool) -> tuple[UUID, str]:
    key = sample.corrected_version_id
    parent = await db.scalar(
        select(Task).where(
            Task.kind == "live_segment.correct",
            Task.state == "SUCCESS",
            Task.result_manifest.contains(
                {
                    "simulated": True,
                    "anchor_id": str(sample.anchor_id),
                    "result_version_ids": [str(key)],
                }
            ),
        )
    )
    if not parent or not parent.content_id:
        raise ValueError("缺少已发布校对任务")
    data = parent.input_manifest["semantic_inputs"]
    original = Correction.model_validate(data["correction"])
    if (original.segment_id, original.raw_version_id, original.anchor_id) != (
        sample.segment_id,
        sample.raw_version_id,
        sample.anchor_id,
    ):
        raise ValueError("校对来源不符")
    # 按校对发布相同的顺序锁分片和当前文档，再锁定时间轴读取的父版本。
    spec = original.model_copy(update={"base_version_id": key})
    _, _, doc, version = await _snapshot(db, parent.content_id, spec, lock=lock)
    if not doc or doc.state != "active" or not version:
        raise ValueError("校对稿不可用")
    if lock:
        await db.execute(
            select(DocumentVersion.id).where(DocumentVersion.id == key).with_for_update()
        )
    content = await _match(db, CorrectionSample(session_id=sample.session_id, correction=spec))
    if (
        content != parent.content_id
        or version.payload.get("simulated") is not True
        or version.input_hash != canonical_sha256(data)
        or version.body != original.output["segments"][0]["corrected_text"]
    ):
        raise ValueError("原稿或校对证据无效")
    if await db.scalar(select(VersionEntity.entity_id).where(VersionEntity.version_id == key)):
        raise ValueError("已有实体关联")
    query = (
        select(FinancialEntity)
        .where(FinancialEntity.id.in_(sample.entity_ids))
        .order_by(FinancialEntity.id)
    )
    if lock:
        query = query.with_for_update(read=True)
    entities = (await db.scalars(query)).all()
    names = {e.name for e in entities}
    if len(names) != len(sample.entity_ids) or any(
        e.namespace != "fixture" or not e.name.strip() or e.name not in version.body
        for e in entities
    ):
        raise ValueError("实体与校对正文不符")
    if await db.scalar(
        select(FinancialEntity.id).where(
            FinancialEntity.name.in_(names), FinancialEntity.id.not_in(sample.entity_ids)
        )
    ):
        raise ValueError("同名实体需要消歧")
    return content, canonical_sha256(
        [[str(e.id), e.kind, e.name, e.external_key] for e in entities]
    )


async def scan_entities(runtime: TaskRuntime, samples: tuple[EntitySample, ...]) -> None:
    if len(samples) > 32:
        raise ValueError("单次最多检查 32 个实体样本")
    scheduled: set[UUID] = set()
    for sample in samples:
        key = sample.corrected_version_id
        if key in scheduled:
            continue
        try:
            async with runtime.database.session() as db:
                content, digest = await _source(db, sample, lock=False)
        except ValueError:
            continue
        except Exception as exc:
            logger.warning("实体样本待核查 version=%s error=%s", key, type(exc).__name__)
            continue
        try:
            await runtime.create_task(
                TaskDraft(
                    kind=KIND,
                    queue="realtime_analysis",
                    workflow_key="live_segment",
                    workflow_version="0.5",
                    scope_key=str(sample.segment_id),
                    node_id="classify_entities",
                    handler=KIND,
                    content_id=content,
                    config_signature=_SIGNATURE,
                    semantic_inputs={"sample": sample.model_dump(mode="json"), "digest": digest},
                )
            )
            scheduled.add(key)
        except Exception as exc:
            logger.warning("实体任务待核查 version=%s error=%s", key, type(exc).__name__)


class EntityHandler:
    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        context.lease.check()
        try:
            data = context.manifest["semantic_inputs"]
            if (
                context.task_kind != KIND
                or context.manifest["config_signature"] != _SIGNATURE
                or not isinstance(data, dict)
            ):
                raise ValueError("实体任务配置不符")
            sample = EntitySample.model_validate(data["sample"])
            async with context.runtime.database.session() as db:
                content, digest = await _source(db, sample, lock=False)
            if digest != data["digest"]:
                raise ValueError("实体目录已变化")
        except (KeyError, ValueError, TypeError, IndexError, AttributeError) as exc:
            raise WorkerExecutionError(
                "INVALID_ENTITY_SAMPLE", "实体输入不可用", retryable=False, side_effect_state="none"
            ) from exc

        async def publish(db: AsyncSession, task: Task) -> dict[str, object]:
            if (
                task.content_id != content
                or task.input_manifest != context.manifest
                or await _source(db, sample, lock=True) != (content, digest)
            ):
                raise ValueError("实体发布证据已变化")
            for entity in sample.entity_ids:
                db.add(
                    VersionEntity(
                        version_id=sample.corrected_version_id, entity_id=entity, role="mention"
                    )
                )
            await db.flush()
            return {
                "simulated": True,
                "corrected_version_id": str(sample.corrected_version_id),
                "entity_ids": list(map(str, sample.entity_ids)),
            }

        return ExecutionOutcome(TaskState.SUCCESS, {}, publish=publish)
