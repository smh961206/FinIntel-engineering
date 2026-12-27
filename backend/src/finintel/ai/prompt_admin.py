"""提示词目录、审阅草稿和无供应商调用的编译预览。"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal, cast
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Select, and_, case, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.errors import ResultVersionConflict, StrictJSONError
from finintel.ai.models import PromptEnvelope, RunMode
from finintel.ai.prompt_review import (
    REAL_KINDS,
    REVIEW_KIND,
    REVIEW_KINDS,
    ReviewSpec,
    ReviewWrite,
    build_spec,
    current_snapshot,
    frozen_snapshots,
    review_source_blocked,
)
from finintel.ai.prompts import PromptCompiler, PromptSnapshot, PromptVersionService, _version_hash
from finintel.ai.resources import AIResources, ResourceError
from finintel.ai.strict_json import strict_dumps
from finintel.ai.summary_history import SummaryHistory, read_history
from finintel.ai.summary_stages import summary_profile
from finintel.db.models import (
    AgentPromptVersion,
    AgentRun,
    ApiIdempotency,
    AuditLog,
    Content,
    LiveSession,
    PromptTemplate,
    PromptVersion,
    ProviderConfig,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.db.pagination import count_matches, page_snapshot
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork
from finintel.runtime.api import Dependency
from finintel.runtime.errors import InvalidTaskInput
from finintel.runtime.models import Accepted, Ack
from finintel.runtime.models import TaskReviewDetail as ReviewResult
from finintel.runtime.service import TaskDraft, TaskRuntime
from finintel.runtime.states import TaskState
from finintel.runtime.task_context import read_task_contexts
from finintel.summary_phases import EDITIONS, PROFILE_PHASES, REPLAY_PHASES
from finintel.task_stages import task_stage

Integration = Literal["pilot", "offline", "planned", "shared"]
State = Literal["draft", "published", "discarded", "retired"]
Limit = Annotated[int, Query(ge=1, le=100)]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]
Match = Annotated[str, Header(alias="If-Match")]


class Template(BaseModel):
    id: UUID
    key: str
    name: str
    integration: Integration
    published_version_id: UUID | None
    revision: int


class TemplatePage(BaseModel):
    items: list[Template]
    next_cursor: str | None


class Version(BaseModel):
    id: UUID
    template_id: UUID
    revision: int
    state: State
    body: str
    model_role: str
    schema_ref: str
    output_schema: dict[str, Any]
    required_payload_keys: tuple[str, ...]
    allowed_modes: tuple[str, ...]
    created_at: datetime
    change_reason: str | None
    etag: str


class VersionPage(BaseModel):
    total_count: int = Field(ge=0)
    items: list[Version]
    next_cursor: str | None


class DraftWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version_id: UUID
    body: str = Field(min_length=1, max_length=100_000)
    model_role: str
    schema_ref: str
    change_reason: str = Field(min_length=1, max_length=500)

    @field_validator("body", "change_reason")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("正文和修改说明不得为空")
        return value


class PreviewWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_id: UUID
    payload: dict[str, Any]


class Preview(BaseModel):
    system_message: str
    data_message: str
    schema_hash: str


class DiscardWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_published_version_id: UUID


class ReleaseWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_published_version_id: UUID
    test_task_ids: tuple[UUID, ...] = Field(min_length=1, max_length=100)
    review_note: str = Field(min_length=1, max_length=500)


class RollbackWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_published_version_id: UUID
    reason: str = Field(min_length=1, max_length=500)


class ReviewView(BaseModel):
    summary_phase: str | None = None
    id: UUID
    state: TaskState
    task_code: str
    mode: Literal["replay", "provider"]
    candidate_version_id: UUID
    baseline_version_id: UUID
    created_at: datetime
    result: ReviewResult | None
    reason: str | None


class ReviewPage(BaseModel):
    items: list[ReviewView]


class SampleView(BaseModel):
    id: UUID
    task_code: str
    content_id: UUID
    created_at: datetime
    provider: str
    content_title: str
    input_version_ids: tuple[UUID, ...]


class SamplePage(BaseModel):
    items: list[SampleView]


class RunView(BaseModel):
    id: UUID
    task_code: str
    provider: str
    model: str
    state: str
    version_id: UUID
    revision: int
    created_at: datetime
    finished_at: datetime | None
    cost_cny: str
    cost_unknown: bool
    compiled_prompt: str | None
    task_id: UUID | None
    task_kind: str | None
    task_stage: str | None = None
    content_title: str | None
    creator_name: str | None


class RunPage(BaseModel):
    items: list[RunView]


def same_review_model(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """手动评测固定模型，编译后的输入长度随模板变化。旧快照仍须完全一致。"""
    if left == right:
        return True
    for snapshot in (left, right):
        chars = snapshot.get("input_chars")
        if snapshot.get("selection") != "manual" or type(chars) is not int or chars < 0:
            return False
    return {**left, "input_chars": 0} == {**right, "input_chars": 0}


def version_etag(version: PromptVersion) -> str:
    return f'"prompt-{version.id}-{version.state}-{_version_hash(version)}"'


def _consistent_report(task: Task, spec: ReviewSpec, report: ReviewResult) -> bool:
    request = spec.request
    sides = (report.baseline, report.candidate)
    if (
        task.state != TaskState.SUCCESS
        or report.mode != request.mode
        or report.task_code != request.task_code
        or not report.sample_version_ids
        or request.baseline_version_id not in spec.baseline_ids
        or request.candidate_version_id == request.baseline_version_id
        or spec.candidate_ids
        != tuple(
            request.candidate_version_id if v == request.baseline_version_id else v
            for v in spec.baseline_ids
        )
        or report.baseline.model != report.candidate.model
        or any(
            not side.valid
            or side.reason
            or not side.output
            or not side.model.strip()
            or side.cost_unknown
            for side in sides
        )
    ):
        return False
    if report.mode == "replay":
        return (
            task.kind == REVIEW_KIND
            and report.sample_version_ids == request.sample_version_ids
            and report.baseline.model == request.model_label
            and report.baseline.output == request.baseline_output
            and report.candidate.output == request.candidate_output
        )
    if (
        task.kind != REAL_KINDS.get(report.task_code)
        or report.baseline.agent_run_id == report.candidate.agent_run_id
    ):
        return False
    for side in sides:
        if (
            side.agent_run_id is None
            or "cost_unknown" not in side.model_fields_set
            or not side.cost_cny
        ):
            return False
        try:
            amount = Decimal(side.cost_cny)
        except InvalidOperation:
            return False
        if not amount.is_finite() or amount < 0:
            return False
    return True


def _checked_report(task: Task, spec: ReviewSpec) -> ReviewResult | None:
    """历史标志只能收紧，不能覆盖实际结论或把字符串当成布尔值。"""
    raw = task.result_manifest.get("prompt_review")
    if not isinstance(raw, dict):
        return None
    try:
        report = ReviewResult.model_validate_json(strict_dumps(raw), strict=True)
    except (ValueError, StrictJSONError):
        return None
    if report.safe_to_review and not _consistent_report(task, spec, report):
        return report.model_copy(update={"safe_to_review": False})
    return report


def review_view(task: Task) -> ReviewView:
    spec = ReviewSpec.model_validate(task.input_manifest["semantic_inputs"])
    phase: str | None = spec.summary_phase
    if spec.request.task_code == "PT-010" and spec.request.envelope:
        payload = spec.request.envelope.payload
        value = payload.get("edition")
        if isinstance(value, str) and value in EDITIONS:
            phase = value
        elif "edition" not in payload and payload.get("timeline"):
            phase = PROFILE_PHASES[summary_profile(payload, None)]
    return ReviewView(
        summary_phase=phase,
        id=task.id,
        state=TaskState(task.state),
        task_code=spec.request.task_code,
        mode=spec.request.mode,
        candidate_version_id=spec.request.candidate_version_id,
        baseline_version_id=spec.request.baseline_version_id,
        created_at=task.created_at,
        result=_checked_report(task, spec),
        reason=task.control_reason,
    )


async def claim_receipt(
    db: AsyncSession, digest: Callable[[bytes], str], operation: str, key: str, payload: str
) -> ApiIdempotency:
    identity = ("local", operation, digest(key.encode()))
    checksum = digest(payload.encode())
    await db.execute(
        insert(ApiIdempotency)
        .values(
            actor_scope=identity[0],
            operation_id=identity[1],
            idempotency_key=identity[2],
            request_digest=checksum,
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
        .on_conflict_do_nothing()
    )
    receipt = await db.get(ApiIdempotency, identity, with_for_update=True)
    if receipt is None or receipt.request_digest != checksum:
        raise HTTPException(409, "幂等键已用于其他请求")
    return receipt


async def lock_template_versions(
    db: AsyncSession, version_id: UUID, match: str, expected: UUID, *, single_template: bool = False
) -> tuple[PromptTemplate, PromptVersion, list[PromptVersion]]:
    # 公共层发布与任务模板发布在同一短事务内互斥，验证证据时基线稳定。
    targets = select(PromptTemplate.id).where(PromptTemplate.creator_id.is_(None))
    if single_template:
        targets = targets.where(
            PromptTemplate.id
            == select(PromptVersion.template_id)
            .where(PromptVersion.id == version_id)
            .scalar_subquery()
        )
    await db.execute(targets.order_by(PromptTemplate.code).with_for_update())
    version = await get_version(db, version_id)
    template = await get_template(db, version.template_id)
    versions = list(
        (
            await db.scalars(select(PromptVersion).where(PromptVersion.template_id == template.id))
        ).all()
    )
    active = next((row for row in versions if row.state == "published"), None)
    if version_etag(version) != match or active is None or active.id != expected:
        raise HTTPException(412, "版本或当前发布基线已更新，请刷新")
    return template, version, versions


async def _settled_review_costs(db: AsyncSession, report: ReviewResult) -> bool:
    """每个有效预留恰好对应一笔真实结算，缺账不得计为零元。"""
    expected = {
        side.agent_run_id: Decimal(side.cost_cny)
        for side in (report.baseline, report.candidate)
        if side.agent_run_id is not None and side.cost_cny is not None
    }
    if len(expected) != 2:
        return False
    rows = await db.execute(
        select(UsageReservation.agent_run_id, UsageReservation.id, UsageLedger.budget_amount)
        .select_from(UsageReservation)
        .outerjoin(
            UsageLedger,
            and_(
                UsageLedger.reservation_id == UsageReservation.id,
                UsageReservation.state == "settled",
                UsageLedger.provider == "deepseek",
                UsageLedger.budget_currency == "CNY",
                UsageLedger.usage.contains({"simulated": False, "real_supplier_spend": True}),
            ),
        )
        .where(
            UsageReservation.agent_run_id.in_(expected.keys()), UsageReservation.state != "released"
        )
    )
    seen: set[UUID] = set()
    totals: dict[UUID, Decimal] = {}
    for run_id, reservation_id, amount in rows:
        if (
            run_id is None
            or reservation_id in seen
            or amount is None
            or not amount.is_finite()
            or amount < 0
        ):
            return False
        seen.add(reservation_id)
        totals[run_id] = totals.get(run_id, Decimal(0)) + amount
    return totals == expected


async def check_release_evidence(
    db: AsyncSession,
    resources: AIResources,
    template: PromptTemplate,
    candidate: PromptVersion,
    body: ReleaseWrite,
) -> None:
    required = (
        {template.code}
        if template.layer == "task"
        else {spec.code for spec in resources.manifest.templates if spec.integration != "planned"}
    )
    passed: set[str] = set()
    for id in set(body.test_task_ids):
        task = await db.get(Task, id)
        if task is None or task.kind not in REVIEW_KINDS or task.state != TaskState.SUCCESS:
            continue
        try:
            spec = ReviewSpec.model_validate(task.input_manifest.get("semantic_inputs"))
        except ValueError:
            continue
        if (
            spec.template_id != template.id
            or spec.request.candidate_version_id != candidate.id
            or spec.request.baseline_version_id != body.expected_published_version_id
            or spec.request.task_code not in required
        ):
            continue
        report = _checked_report(task, spec)
        if report is None or not report.safe_to_review:
            continue
        active = await current_snapshot(db, resources, spec.request.task_code)
        if tuple(v.id for v in active.versions) != spec.baseline_ids:
            continue
        try:
            await frozen_snapshots(db, resources, spec)
        except ValueError:
            continue
        # 已纳入真实试用的场景需要真实供应商测试，手动回放不能代替该门槛。
        if active.template.integration == "pilot" and report.mode != "provider":
            continue
        if report.mode == "provider":
            if report.baseline.agent_run_id is None or report.candidate.agent_run_id is None:
                continue
            old_run = await db.get(AgentRun, report.baseline.agent_run_id)
            new_run = await db.get(AgentRun, report.candidate.agent_run_id)
            if (
                old_run is None
                or new_run is None
                or not same_review_model(old_run.model_snapshot, new_run.model_snapshot)
                or old_run.model_snapshot.get("provider") != "deepseek"
                or old_run.model_snapshot.get("model_id") != report.baseline.model
                or old_run.provider_config_id != new_run.provider_config_id
                or old_run.state != "VALIDATED"
                or new_run.state != "VALIDATED"
            ):
                continue
            # 所有真实评测均须核验同一任务、尝试、输入和各自的冻结版本。
            if (
                old_run.id == new_run.id
                or not old_run.input_manifest.get("envelope_hash")
                or old_run.input_manifest["envelope_hash"]
                != new_run.input_manifest.get("envelope_hash")
                or old_run.task_attempt_id != new_run.task_attempt_id
                or not old_run.task_attempt_id
                or await db.scalar(
                    select(TaskAttempt.task_id).where(TaskAttempt.id == old_run.task_attempt_id)
                )
                != task.id
                or any(
                    run.agent_kind != spec.request.task_code
                    or run.input_manifest.get("prompt_version_ids") != [str(v) for v in ids]
                    or run.input_manifest.get("input_version_ids")
                    != [str(v) for v in report.sample_version_ids]
                    for run, ids in (
                        (old_run, spec.baseline_ids),
                        (new_run, spec.candidate_ids),
                    )
                )
            ):
                continue
            if not await _settled_review_costs(db, report):
                continue
            provider = (
                await db.get(ProviderConfig, new_run.provider_config_id)
                if new_run.provider_config_id
                else None
            )
            if (
                provider is None
                or not provider.active
                or provider.config.get("config_version")
                != new_run.model_snapshot.get("config_version")
                or str(provider.config.get("runtime_revision", 1))
                != str(new_run.model_snapshot.get("runtime_revision", 1))
            ):
                continue
        passed.add(spec.request.task_code)
    if required - passed:
        raise HTTPException(
            409, "缺少基线一致且通过校验的评测：" + "、".join(sorted(required - passed))
        )


def _template_display_name(resources: AIResources, row: PromptTemplate) -> str:
    if row.layer != "task":
        return row.name
    try:
        return resources.manifest.template(row.code).name
    except ResourceError:
        return row.name


def template_integration(resources: AIResources, row: PromptTemplate) -> Integration:
    if row.layer != "task":
        return "shared"
    return resources.manifest.template(row.code).integration


def version_view(resources: AIResources, template: PromptTemplate, row: PromptVersion) -> Version:
    spec = resources.manifest.template(template.code) if template.layer == "task" else None
    reason = row.variables.get("change_reason")
    return Version(
        id=row.id,
        template_id=row.template_id,
        revision=row.revision,
        state=cast(State, row.state),
        body=row.body,
        model_role=spec.model_role if spec else "",
        schema_ref=spec.output_schema if spec else "",
        output_schema=row.output_schema or (resources.schema(spec.output_schema) if spec else {}),
        required_payload_keys=spec.required_payload_keys if spec else (),
        allowed_modes=spec.allowed_modes if spec else (),
        created_at=row.created_at,
        change_reason=reason if isinstance(reason, str) else None,
        etag=version_etag(row),
    )


async def get_template(db: AsyncSession, id: UUID) -> PromptTemplate:
    row = await db.get(PromptTemplate, id)
    if row is None or row.creator_id is not None:
        raise HTTPException(404, "提示词模板不存在")
    return row


async def get_version(db: AsyncSession, id: UUID) -> PromptVersion:
    row = await db.get(PromptVersion, id)
    if row is None:
        raise HTTPException(404, "提示词版本不存在")
    return row


def template_view(
    resources: AIResources, row: PromptTemplate, revision: int | None, published: UUID | None
) -> Template:
    return Template(
        id=row.id,
        key=row.code,
        name=_template_display_name(resources, row),
        integration=template_integration(resources, row),
        revision=revision or 0,
        published_version_id=published,
    )


def template_query() -> Select[PromptTemplate, int, UUID]:
    revision = (
        select(func.max(PromptVersion.revision))
        .where(PromptVersion.template_id == PromptTemplate.id, PromptVersion.state != "discarded")
        .correlate(PromptTemplate)
        .scalar_subquery()
    )
    published = (
        select(PromptVersion.id)
        .where(
            PromptVersion.template_id == PromptTemplate.id,
            PromptVersion.state == "published",
        )
        .correlate(PromptTemplate)
        .scalar_subquery()
    )
    return select(PromptTemplate, revision, published).where(PromptTemplate.creator_id.is_(None))


def build_prompt_admin_router(
    database: Database,
    repo_root: Path,
    digest: Callable[[bytes], str],
    *,
    task_runtime: TaskRuntime | None = None,
    require_session: Dependency,
    require_csrf: Dependency,
) -> APIRouter:
    router = APIRouter(tags=["prompts"], dependencies=[Depends(require_session)])
    writes = [Depends(require_csrf)]

    @lru_cache(maxsize=1)
    def resources() -> AIResources:
        return AIResources(repo_root)

    @router.get("/prompts", operation_id="listPrompts")
    async def list_templates(limit: Limit = 50, cursor: str | None = None) -> TemplatePage:
        async with database.session() as db:
            query = template_query().where(PromptTemplate.code != "PT-004")
            if cursor:
                query = query.where(PromptTemplate.code > cursor)
            rows = list(
                (await db.execute(query.order_by(PromptTemplate.code).limit(limit + 1))).all()
            )
            return TemplatePage(
                items=[
                    template_view(resources(), row, revision, published)
                    for row, revision, published in rows[:limit]
                ],
                next_cursor=rows[limit - 1][0].code if len(rows) > limit else None,
            )

    @router.get("/prompts/{id}", operation_id="getPromptsItem")
    async def read_template(id: UUID) -> Template:
        async with database.session() as db:
            row = (await db.execute(template_query().where(PromptTemplate.id == id))).one_or_none()
            if row is None:
                raise HTTPException(404, "提示词模板不存在")
            return template_view(resources(), row[0], row[1], row[2])

    @router.get("/prompts/{id}/versions", operation_id="listPromptVersions")
    async def list_versions(
        id: UUID, limit: Limit = 50, cursor: str | None = None, discarded_only: bool = False
    ) -> VersionPage:
        async with database.session() as db:
            await page_snapshot(db)
            template = await get_template(db, id)
            query = select(PromptVersion).where(
                PromptVersion.template_id == id,
                PromptVersion.state == "discarded"
                if discarded_only
                else PromptVersion.state != "discarded",
            )
            total = await count_matches(db, query)
            if cursor is not None:
                try:
                    before = int(cursor)
                    if before <= 0:
                        raise ValueError
                except ValueError as error:
                    raise HTTPException(422, "无效版本游标") from error
                query = query.where(PromptVersion.revision < before)
            rows = list(
                (
                    await db.scalars(query.order_by(PromptVersion.revision.desc()).limit(limit + 1))
                ).all()
            )
            return VersionPage(
                total_count=total,
                items=[version_view(resources(), template, row) for row in rows[:limit]],
                next_cursor=str(rows[limit - 1].revision) if len(rows) > limit else None,
            )

    @router.get("/prompt-versions/{id}", operation_id="getPromptVersion")
    async def read_version(id: UUID, response: Response) -> Version:
        async with database.session() as db:
            row = await get_version(db, id)
            template = await get_template(db, row.template_id)
            response.headers["ETag"] = version_etag(row)
            return version_view(resources(), template, row)

    @router.post("/prompts/{id}/versions", operation_id="createPromptDraft", dependencies=writes)
    async def create_draft(id: UUID, body: DraftWrite, idempotency_key: Key) -> Version:
        async with UnitOfWork(database.session_factory) as uow:
            db = uow.session
            receipt = await claim_receipt(
                db, digest, "createPromptDraft", idempotency_key, f"{id}:{body.model_dump_json()}"
            )
            if receipt.response_body is not None:
                return Version.model_validate(receipt.response_body)
            template = await get_template(db, id)
            base = await get_version(db, body.base_version_id)
            if base.template_id != id:
                raise HTTPException(409, "基线不属于当前模板")
            view = version_view(resources(), template, base)
            if body.model_role != view.model_role or body.schema_ref != view.schema_ref:
                raise HTTPException(422, "模型角色与输出契约由已登记模板决定")
            service = PromptVersionService(database, resources())
            try:
                row = await service.create_review_draft(
                    db,
                    code=template.code,
                    base_version_id=base.id,
                    body=body.body,
                    reason=body.change_reason,
                )
            except ResultVersionConflict as error:
                raise HTTPException(409, str(error)) from error
            result = version_view(resources(), template, row)
            receipt.response_status = 200
            receipt.response_body = result.model_dump(mode="json")
            db.add(
                AuditLog(
                    actor="local",
                    operation="prompt.draft_created",
                    object_id=row.id,
                    changes={"template_code": template.code, "base_version_id": str(base.id)},
                )
            )
            await uow.commit()
            return result

    @router.post("/prompts/{id}/preview", operation_id="previewPrompt", dependencies=writes)
    async def preview(id: UUID, body: PreviewWrite, idempotency_key: Key) -> Preview:
        # Repository POST contract requires a request key. Compilation has no persisted effects.
        del idempotency_key
        async with database.session() as db:
            template = await get_template(db, id)
            candidate = await get_version(db, body.version_id)
            if (
                candidate.template_id != id
                or template.layer != "task"
                or candidate.state == "discarded"
            ):
                raise HTTPException(422, "请选择当前任务模板的版本")
        service = PromptVersionService(database, resources())
        baseline = await service.published_snapshot(template.code)
        snapshot = PromptSnapshot(
            candidate, baseline.global_layer, baseline.finance_layer, baseline.template
        )
        if len(body.model_dump_json()) > 100_000:
            raise HTTPException(422, "编译样本过长")
        envelope = PromptEnvelope(
            task_code=template.code,
            mode=RunMode(baseline.template.allowed_modes[0]),
            as_of=datetime.now(UTC),
            knowledge_cutoff=None,
            payload=body.payload,
        )
        result = PromptCompiler(resources()).compile(snapshot, envelope)
        system, data = result.messages
        return Preview(
            system_message=system.content, data_message=data.content, schema_hash=result.schema_hash
        )

    @router.get("/prompts/{id}/summary-history", operation_id="listPromptSummaryHistory")
    async def summary_history(id: UUID, content_id: UUID) -> SummaryHistory:
        async with database.session() as db:
            template = await get_template(db, id)
            if template.code != "PT-010":
                raise HTTPException(422, "仅整场总结支持历史报告对照")
            return await read_history(db, id, content_id)

    @router.get("/prompts/{id}/samples", operation_id="listPromptSamples")
    async def list_samples(id: UUID, task_code: str) -> SamplePage:
        async with database.session() as db:
            template = await get_template(db, id)
            if template.layer == "task" and template.code != task_code:
                raise HTTPException(422, "历史样本场景不匹配")
            run_code = "PT-010" if task_code == "PT-027" else task_code
            filters = []
            if task_code in ("PT-003", "PT-004", "PT-010", "PT-027"):
                filters.extend(
                    [
                        Task.input_manifest["runtime_handler"].astext == "live.analysis",
                        AgentRun.model_snapshot["provider"].astext == "deepseek",
                        Task.content_id.in_(
                            select(LiveSession.content_id).where(
                                LiveSession.state == "CLOSED", LiveSession.ended_at.is_not(None)
                            )
                        ),
                    ]
                )
            sample_phase = func.coalesce(
                AgentRun.input_manifest["analysis_payload"]["edition"].astext,
                Task.input_manifest["semantic_inputs"]["edition"].astext,
                case(
                    PROFILE_PHASES,
                    value=AgentRun.model_snapshot["request_profile"].astext,
                ),
            )
            if task_code == "PT-010":
                filters.append(sample_phase.in_(REPLAY_PHASES))
            rows = (
                await db.execute(
                    select(
                        AgentRun,
                        Task.content_id,
                        Content.title,
                        sample_phase,
                    )
                    .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                    .join(Task, Task.id == TaskAttempt.task_id)
                    .join(Content, Content.id == Task.content_id)
                    .where(
                        Content.archived_at.is_(None),
                        AgentRun.agent_kind == run_code,
                        AgentRun.state == "VALIDATED",
                        Task.content_id.is_not(None),
                        ~Task.kind.in_(REVIEW_KINDS),
                        ~review_source_blocked(),
                        *filters,
                    )
                    .order_by(AgentRun.created_at.desc())
                    .limit(50)
                )
            ).all()
            return SamplePage(
                items=[
                    SampleView(
                        id=run.id,
                        task_code=task_code,
                        content_id=owner,
                        created_at=run.created_at,
                        provider=str(run.model_snapshot.get("provider", "")),
                        content_title=f"{title} · {phase}" if phase else title,
                        input_version_ids=tuple(run.input_manifest.get("input_version_ids", [])),
                    )
                    for run, owner, title, phase in rows
                    if owner is not None
                ]
            )

    @router.post(
        "/prompts/{id}/test", operation_id="testPrompt", dependencies=writes, status_code=202
    )
    async def test_prompt(
        id: UUID, body: ReviewWrite, idempotency_key: Key, response: Response
    ) -> Accepted:
        if task_runtime is None:
            raise HTTPException(503, "评测任务调度未接入")
        key = digest(f"prompt-review:{idempotency_key}".encode())
        task_id = uuid5(NAMESPACE_URL, key)
        checksum = digest(f"{id}:{body.model_dump_json()}".encode())

        async def existing() -> Task | None:
            async with database.session() as db:
                row = await db.get(Task, task_id)
                if row is not None and row.input_manifest.get("request_digest") != checksum:
                    raise HTTPException(409, "幂等键已用于其他评测")
                return row

        row = await existing()
        if row is None:
            async with database.session() as db:
                template = await get_template(db, id)
                try:
                    spec = await build_spec(db, resources(), template, body)
                except (ValueError, KeyError) as error:
                    raise HTTPException(422, str(error)) from error
            draft = TaskDraft(
                task_id=task_id,
                kind=REAL_KINDS[body.task_code] if body.mode == "provider" else REVIEW_KIND,
                queue="batch_analysis",
                workflow_key="prompt.review",
                workflow_version="1",
                scope_key=key,
                node_id="compare_versions",
                semantic_inputs=spec.model_dump(mode="json"),
                config_signature="prompt-review-v1",
                input_manifest={"request_digest": checksum},
                handler="prompt.review",
                content_id=spec.content_id,
                external_side_effects=body.mode == "provider",
            )
            try:
                row = (await task_runtime.create_task(draft)).task
            except InvalidTaskInput as error:
                raise HTTPException(422, str(error)) from error
            except IntegrityError:
                row = await existing()
                if row is None:
                    raise
            if row.input_manifest.get("request_digest") != checksum:
                raise HTTPException(409, "幂等键已用于其他评测")
        response.headers["Location"] = f"/api/v1/tasks/{row.id}"
        return Accepted(
            task_id=row.id,
            state=TaskState(row.state),
            status_url=f"/api/v1/tasks/{row.id}",
            resource_id=id,
            resource_url=f"/prompts/{id}",
        )

    @router.get("/prompts/{id}/tests", operation_id="listPromptTests")
    async def list_tests(id: UUID) -> ReviewPage:
        async with database.session() as db:
            await get_template(db, id)
            rows = (
                await db.scalars(
                    select(Task)
                    .where(
                        Task.kind.in_(REVIEW_KINDS),
                        Task.input_manifest["semantic_inputs"]["template_id"].astext == str(id),
                    )
                    .order_by(Task.created_at.desc())
                    .limit(100)
                )
            ).all()
            return ReviewPage(items=[review_view(row) for row in rows])

    @router.post(
        "/prompt-versions/{id}/discard", operation_id="discardPromptDraft", dependencies=writes
    )
    async def discard_draft(
        id: UUID, body: DiscardWrite, idempotency_key: Key, if_match: Match
    ) -> Ack:
        async with UnitOfWork(database.session_factory) as uow:
            db = uow.session
            receipt = await claim_receipt(
                db,
                digest,
                "discardPromptDraft",
                idempotency_key,
                f"{id}:{if_match}:{body.model_dump_json()}",
            )
            if receipt.response_body is not None:
                return Ack.model_validate(receipt.response_body)
            template, candidate, _ = await lock_template_versions(
                db, id, if_match, body.expected_published_version_id, single_template=True
            )
            if candidate.state != "draft" or candidate.published_at is not None:
                raise HTTPException(409, "只能丢弃未发布的草稿")
            candidate.state = "discarded"
            db.add(
                AuditLog(
                    actor="local",
                    operation="prompt.draft_discarded",
                    object_id=candidate.id,
                    changes={
                        "template_code": template.code,
                        "revision": candidate.revision,
                        "published_version_id": str(body.expected_published_version_id),
                    },
                )
            )
            receipt.response_status = 200
            receipt.response_body = Ack().model_dump(mode="json")
            await uow.commit()
            return Ack()

    @router.post("/prompt-versions/{id}/publish", operation_id="publishPrompt", dependencies=writes)
    async def publish(id: UUID, body: ReleaseWrite, idempotency_key: Key, if_match: Match) -> Ack:
        if not body.review_note.strip():
            raise HTTPException(422, "请输入人工评审说明")
        async with UnitOfWork(database.session_factory) as uow:
            db = uow.session
            receipt = await claim_receipt(
                db,
                digest,
                "publishPrompt",
                idempotency_key,
                f"{id}:{if_match}:{body.model_dump_json()}",
            )
            if receipt.response_body is not None:
                return Ack.model_validate(receipt.response_body)
            template, candidate, versions = await lock_template_versions(
                db, id, if_match, body.expected_published_version_id
            )
            if candidate.state != "draft":
                raise HTTPException(409, "只能发布已经评审的草稿")
            await check_release_evidence(db, resources(), template, candidate, body)
            await PromptVersionService(database, resources()).publish_locked(
                db, candidate, versions
            )
            db.add(
                AuditLog(
                    actor="local",
                    operation="prompt.published",
                    object_id=candidate.id,
                    changes={
                        "review_note": body.review_note,
                        "test_task_ids": [str(id) for id in body.test_task_ids],
                    },
                )
            )
            receipt.response_status = 200
            receipt.response_body = Ack().model_dump(mode="json")
            await uow.commit()
            return Ack()

    @router.post(
        "/prompt-versions/{id}/rollback", operation_id="rollbackPrompt", dependencies=writes
    )
    async def rollback(id: UUID, body: RollbackWrite, idempotency_key: Key, if_match: Match) -> Ack:
        if not body.reason.strip():
            raise HTTPException(422, "请输入回滚原因")
        async with UnitOfWork(database.session_factory) as uow:
            db = uow.session
            receipt = await claim_receipt(
                db,
                digest,
                "rollbackPrompt",
                idempotency_key,
                f"{id}:{if_match}:{body.model_dump_json()}",
            )
            if receipt.response_body is not None:
                return Ack.model_validate(receipt.response_body)
            template, target, versions = await lock_template_versions(
                db, id, if_match, body.expected_published_version_id
            )
            active = next(row for row in versions if row.state == "published")
            if target.state != "retired" or target.output_schema != active.output_schema:
                raise HTTPException(409, "历史版本与当前输出契约不兼容，请重新评测")
            restored = await PromptVersionService(database, resources()).rollback_locked(
                db, template, target, versions, body.reason
            )
            db.add(
                AuditLog(
                    actor="local",
                    operation="prompt.rollback",
                    object_id=restored.id,
                    changes={"target_id": str(target.id), "reason": body.reason},
                )
            )
            receipt.response_status = 200
            receipt.response_body = Ack().model_dump(mode="json")
            await uow.commit()
            return Ack()

    @router.get("/prompts/{id}/runs", operation_id="listPromptRuns")
    async def list_runs(id: UUID, limit: Limit = 50) -> RunPage:
        async with database.session() as db:
            await get_template(db, id)
            rows = (
                await db.execute(
                    select(AgentRun, PromptVersion, Task)
                    .join(AgentPromptVersion, AgentPromptVersion.agent_run_id == AgentRun.id)
                    .join(PromptVersion, PromptVersion.id == AgentPromptVersion.prompt_version_id)
                    .outerjoin(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                    .outerjoin(Task, Task.id == TaskAttempt.task_id)
                    .where(PromptVersion.template_id == id)
                    .order_by(AgentRun.created_at.desc())
                    .limit(limit)
                )
            ).all()
            ids = [run.id for run, _, _ in rows]
            tasks = list({task.id: task for _, _, task in rows if task is not None}.values())
            contexts = await read_task_contexts(db, tasks) if tasks else {}
            costs = dict(
                (
                    await db.execute(
                        select(UsageReservation.agent_run_id, func.sum(UsageLedger.budget_amount))
                        .join(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
                        .where(UsageReservation.agent_run_id.in_(ids))
                        .group_by(UsageReservation.agent_run_id)
                    )
                ).all()
            )
            unknown = set(
                (
                    await db.scalars(
                        select(UsageReservation.agent_run_id).where(
                            UsageReservation.agent_run_id.in_(ids),
                            UsageReservation.state.in_(("unknown", "reserved", "submitted")),
                        )
                    )
                ).all()
            )
            return RunPage(
                items=[
                    RunView(
                        id=run.id,
                        task_code=run.agent_kind,
                        provider=str(run.model_snapshot.get("provider", "")),
                        model=str(run.model_snapshot.get("model_id", "")),
                        state=run.state,
                        version_id=version.id,
                        revision=version.revision,
                        created_at=run.created_at,
                        finished_at=run.finished_at,
                        cost_cny=str(costs.get(run.id) or 0),
                        cost_unknown=run.id in unknown,
                        compiled_prompt=run.compiled_prompt,
                        task_id=task.id if task is not None else None,
                        task_kind=task.kind if task is not None else None,
                        task_stage=(
                            task_stage(task.kind, task.input_manifest) if task is not None else None
                        ),
                        content_title=(
                            contexts[task.id].content_title
                            if task is not None and task.id in contexts
                            else None
                        ),
                        creator_name=(
                            contexts[task.id].creator_name
                            if task is not None and task.id in contexts
                            else None
                        ),
                    )
                    for run, version, task in rows
                ]
            )

    return router
