"""Bounded deterministic Agent Runtime built on the M0-04 task authority."""

from __future__ import annotations

import asyncio
import hashlib
import math
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import Field, ValidationError
from sqlalchemy import select

from finintel.ai.budget import (
    BudgetReservation,
    BudgetService,
    BudgetWaiting,
)
from finintel.ai.errors import (
    AgentCancelled,
    AgentLimitExceeded,
    AgentUnknownExternalEffect,
    BudgetAdmissionRejected,
    FailureStage,
    ProviderCallError,
    ProviderPriceUnknown,
    SchemaValidationError,
    SemanticValidationError,
    StrictJSONError,
    ToolBudgetRejected,
)
from finintel.ai.glossary_usage import glossary_snapshot
from finintel.ai.models import (
    AgentDecision,
    AgentOutcomeKind,
    AgentRequest,
    AgentRunOutcome,
    AgentRunState,
    AgentTrace,
    ChatMessage,
    ChatRequest,
    ChatResponse,
    CompiledPrompt,
    PromptRequestSnapshot,
    ProviderUsage,
    ToolCallState,
    ToolResultEnvelope,
)
from finintel.ai.prompt_governance import DECISION_PROTOCOL, REPAIR_PROTOCOL, TOOL_RESULT_PREFIX
from finintel.ai.prompts import PromptCompiler, PromptSnapshot, PromptVersionService
from finintel.ai.providers import ProviderRegistry
from finintel.ai.resources import AIResources, canonical_sha256
from finintel.ai.scene_routing import FrozenRoute, model_scene
from finintel.ai.service_policy import read_policy
from finintel.ai.strict_json import strict_dumps
from finintel.ai.summary_repair import NumberRepair
from finintel.ai.summary_stages import compact_summary_refs, summary_profile
from finintel.ai.tools import ToolRegistry, ToolRunContext
from finintel.ai.validation import (
    ChapterOmission,
    OutputValidator,
    SemanticContext,
    SummaryValidationError,
)
from finintel.db.local_retry import local_transaction
from finintel.db.models import AgentPromptVersion, AgentRun, ToolCall
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork
from finintel.runtime.errors import TaskSuperseded
from finintel.runtime.service import ClaimedAttempt
from finintel.summary_phases import SYNTHESIS_POLICY

AuthorityCheck = Callable[[], Awaitable[None]]


class IncompleteChapter(AgentRunOutcome):
    """未通过整页校验的末轮候选。仅供当前分章在内存中补救，不能作为有效模型输出。"""

    candidate: dict[str, Any] = Field(exclude=True, repr=False)


@dataclass(frozen=True, slots=True)
class _ChatCall:
    response: ChatResponse
    reservation_id: uuid.UUID | None
    simulated_cost: bool
    cost_unknown: bool


class AgentRuntime:
    """Execute a model proposal loop; host code owns every side effect."""

    def __init__(
        self,
        database: Database,
        *,
        resources: AIResources,
        prompts: PromptVersionService,
        providers: ProviderRegistry,
        budgets: BudgetService,
        tools: ToolRegistry,
        validator: OutputValidator,
        compiler: PromptCompiler | None = None,
    ) -> None:
        self.database = database
        self.resources = resources
        self.prompts = prompts
        self.providers = providers
        self.budgets = budgets
        self.tools = tools
        self.validator = validator
        self.compiler = compiler or PromptCompiler(resources)

    async def run(
        self,
        request: AgentRequest,
        claim: ClaimedAttempt,
        *,
        authority_check: AuthorityCheck | None = None,
        before_send: AuthorityCheck | None = None,
        frozen_snapshot: PromptSnapshot | None = None,
        seal_summary: Callable[[uuid.UUID, tuple[uuid.UUID, ...], dict[str, Any]], Awaitable[bool]]
        | None = None,
    ) -> AgentRunOutcome:
        check = authority_check or _noop_authority
        await check()
        snapshot = frozen_snapshot or await self.prompts.published_snapshot(request.task_code)
        if (
            any(version.state == "draft" for version in snapshot.versions)
            and claim.input_manifest.get("runtime_handler") != "prompt.review"
        ):
            raise ValueError("生产任务不得执行草稿版本")
        if snapshot.template.code != request.task_code:
            raise ValueError("提示词快照与执行场景不符")
        compiled = self.compiler.compile(snapshot, request.envelope)
        route_snapshot: dict[str, Any] = {}
        thinking = False
        routed_scene = False
        if request.model_role.removesuffix(".pro") in (
            "live_correction",
            "live_reading_layout",
            "live_analysis",
        ):
            routed_scene = True
            if frozen := claim.input_manifest.get("chat_policy"):
                policy = FrozenRoute.model_validate(frozen)
                if policy.code != request.task_code:
                    raise AgentLimitExceeded("冻结策略与请求场景不匹配")
            else:
                async with self.database.session() as db:
                    version = await read_policy(db)
                policy = FrozenRoute(
                    code=request.task_code,
                    revision=version.revision,
                    route=version.policy.routes.get(
                        request.task_code, model_scene(snapshot.template).defaults
                    ),
                )
            profile = request.extra_metadata.get("request_profile")
            if request.task_code == "PT-010":
                profile = summary_profile(request.envelope.payload, profile)
            route = policy.route.resolve(profile)
            chars = sum(len(message.content) for message in compiled.messages)
            manual = claim.input_manifest.get("runtime_handler") == "prompt.review"
            allowed = {
                "PT-003": ("live_analysis", "live.analysis"),
                "PT-004": ("live_analysis", "live.analysis"),
                "PT-010": ("live_analysis", "live.analysis"),
                "PT-027": ("live_analysis", "live.partial_report"),
                "PT-025": ("live_correction", "live_correct_real"),
                "PT-026": ("live_reading_layout", "transcript.reading_layout"),
            }
            role = request.model_role
            if request.task_code not in allowed:
                raise AgentLimitExceeded("未授权的真实模型场景")
            base_role, handler = allowed[request.task_code]
            if (role.removesuffix(".pro") if manual else role) != base_role or (
                not manual and claim.input_manifest.get("runtime_handler") != handler
            ):
                raise AgentLimitExceeded("真实模型角色与任务不匹配")
            if base_role == "live_analysis" and (
                not request.analysis_content_cap
                or (
                    manual
                    and (
                        authority_check is None
                        or before_send is None
                        or frozen_snapshot is None
                        or not claim.input_manifest.get("external_side_effects")
                    )
                )
            ):
                raise AgentLimitExceeded("主题及整场报告缺少独立单场授权")
            if not manual and route.choose(chars) == "pro":
                role += ".pro"
            limits = request.limits.model_copy(
                update={
                    # 提示词工程保存的模型设置是该场景的权威值。调用方的固定
                    # 限额不能再把它向下截断；累计上限按配置的最大输出与允许
                    # 轮次重算，避免单次额度被旧的累计保护值提前拦住。
                    "max_output_tokens": route.max_tokens,
                    "deadline_seconds": route.timeout_seconds,
                    "max_total_tokens": max(
                        request.limits.max_total_tokens,
                        request.limits.max_rounds
                        * (request.limits.max_input_tokens + route.max_tokens),
                    ),
                }
            )
            thinking = route.thinking
            request = request.model_copy(update={"model_role": role, "limits": limits})
            route_snapshot = {
                "policy_revision": policy.revision,
                "request_profile": profile,
                "thinking": thinking,
                "max_tokens": limits.max_output_tokens,
                "timeout_seconds": limits.deadline_seconds,
                "selection": "manual"
                if manual
                else "conditional"
                if route.upgrade_chars
                else "fixed",
                "input_chars": chars,
            }
        registration = self.providers.registration_for_role(request.model_role)
        if (
            request.model_role.removesuffix(".pro") == "live_analysis"
            and registration.provider_name != "deepseek"
        ):
            raise AgentLimitExceeded("分析必须使用已登记的 DeepSeek 路由")
        run_id = await self._create_run(
            request=request,
            claim=claim,
            compiled=compiled,
            provider_snapshot={
                "provider": registration.provider_name,
                "model_id": registration.model_id,
                "config_version": registration.config_version,
                "provider_config_id": registration.provider_config_id,
                **(
                    {"runtime_revision": registration.runtime_revision}
                    if registration.runtime_revision is not None
                    else {}
                ),
                **(
                    {"credential_revision": registration.credential_revision}
                    if registration.credential_revision is not None
                    else {}
                ),
                "role": request.model_role,
                **route_snapshot,
            },
        )
        reservation_ids: list[uuid.UUID] = []
        tool_call_ids: list[uuid.UUID] = []
        usage = ProviderUsage()
        rounds = 0
        tool_calls = 0
        repairs = 0
        simulated_cost = False
        cost_unknown = False
        messages = _initial_messages(compiled)
        last_error = ""
        spec = claim.input_manifest.get("semantic_inputs")
        bounded = (
            request.task_code == "PT-010"
            and isinstance(spec, dict)
            and claim.input_manifest.get("runtime_handler") == "live.analysis"
            and spec.get("synthesis_policy") == SYNTHESIS_POLICY
            and spec.get("summary_stage") in ("overview", "detail")
        )
        patch: NumberRepair | None = None

        try:
            async with asyncio.timeout(request.limits.deadline_seconds) as deadline:
                while rounds < request.limits.max_rounds:
                    rounds += 1
                    await check()
                    fake_output = (
                        request.fake_chat_outputs[rounds - 1]
                        if rounds - 1 < len(request.fake_chat_outputs)
                        else None
                    )
                    chat = await self._chat_with_budget(
                        thinking=thinking,
                        request=request,
                        run_id=run_id,
                        call_no=rounds,
                        messages=messages,
                        compiled=compiled,
                        fake_output=fake_output,
                        authority_check=check,
                        before_send=before_send or _noop_authority,
                        routed_scene=routed_scene,
                    )
                    usage = _merge_usage(usage, chat.response.usage)
                    if chat.reservation_id is not None:
                        reservation_ids.append(chat.reservation_id)
                    simulated_cost = simulated_cost or chat.simulated_cost
                    if chat.cost_unknown:
                        raise AgentUnknownExternalEffect("model usage requires reconciliation")
                    if usage.input_tokens + usage.output_tokens > request.limits.max_total_tokens:
                        raise AgentLimitExceeded("agent total token limit exceeded")
                    if chat.response.finish_reason != "stop":
                        last_error = (
                            f"provider finish_reason={chat.response.finish_reason}; "
                            "incomplete output is not publishable"
                        )
                        if (
                            rounds < request.limits.max_rounds
                            and repairs < request.limits.max_repairs
                        ):
                            repairs += 1
                            if bounded and chat.response.finish_reason == "length":
                                # 不把残缺 JSON 作为第二轮证据，也避免它占满剩余输入额度。
                                messages = [
                                    *messages,
                                    ChatMessage(
                                        role="system",
                                        content=f"{REPAIR_PROTOCOL}\n校验错误：{last_error}。上轮输出超过当前长度限制，请缩短并保留完整结构与引用。",
                                    ),
                                ]
                            else:
                                messages = _repair_messages(
                                    messages, chat.response.content, last_error
                                )
                            continue
                        raise SchemaValidationError(last_error)
                    try:
                        decision = _parse_decision(chat.response.content)
                    except SchemaValidationError as error:
                        last_error = str(error)
                        if (
                            rounds < request.limits.max_rounds
                            and repairs < request.limits.max_repairs
                        ):
                            repairs += 1
                            messages = _repair_messages(messages, chat.response.content, last_error)
                            continue
                        raise
                    if decision.decision == "refuse":
                        await self._finish_run(run_id, AgentRunState.PARTIAL)
                        return AgentRunOutcome(
                            kind=AgentOutcomeKind.PARTIAL,
                            trace=_trace(
                                run_id,
                                rounds,
                                tool_calls,
                                usage,
                                compiled,
                                reservation_ids,
                                tool_call_ids,
                                repairs,
                                simulated_cost,
                                cost_unknown,
                            ),
                            reason=decision.reason,
                            limitations=(decision.reason or "model refused",),
                        )
                    if decision.decision == "tool":
                        if tool_calls >= request.limits.max_tool_calls:
                            raise AgentLimitExceeded("agent tool-call limit exceeded")
                        tool_calls += 1
                        assert decision.tool_name is not None
                        assert decision.arguments is not None
                        await check()
                        (
                            tool_result,
                            tool_call_id,
                            tool_reservation,
                            tool_unknown,
                        ) = await self._execute_tool(
                            request=request,
                            claim=claim,
                            run_id=run_id,
                            call_no=tool_calls,
                            name=decision.tool_name,
                            arguments=decision.arguments,
                        )
                        tool_call_ids.append(tool_call_id)
                        if tool_reservation is not None:
                            reservation_ids.append(tool_reservation.id)
                            simulated_cost = simulated_cost or tool_reservation.state == "settled"
                        cost_unknown = cost_unknown or tool_unknown
                        if tool_unknown and tool_reservation is not None:
                            raise AgentUnknownExternalEffect(
                                "paid tool outcome is unknown and must be reconciled"
                            )
                        if tool_result.status == "denied":
                            await self._finish_run(run_id, AgentRunState.WAITING_AUTH)
                            return _outcome(
                                AgentOutcomeKind.WAITING_AUTH,
                                run_id,
                                rounds,
                                tool_calls,
                                usage,
                                compiled,
                                reservation_ids,
                                tool_call_ids,
                                repairs,
                                simulated_cost,
                                cost_unknown,
                                reason="tool denied",
                            )
                        messages.append(
                            ChatMessage(
                                role="user",
                                content=TOOL_RESULT_PREFIX
                                + strict_dumps(tool_result.model_dump(mode="json")),
                            )
                        )
                        continue

                    assert decision.output is not None
                    try:
                        validated_output = self.validator.validate_output(
                            decision.output,
                            schema=compiled.output_schema,
                        )
                        if patch:
                            validated_output = self.validator.validate_output(
                                patch.apply(validated_output), schema=compiled.output_schema
                            )
                        self.validator.semantic(
                            request.task_code,
                            validated_output,
                            SemanticContext(
                                envelope=request.envelope,
                                base_version_ref=request.base_version_ref,
                                approvals=request.approvals,
                                program_outcome=request.program_outcome,
                                template_body=snapshot.task.body,
                            ),
                            schema_path=snapshot.template.output_schema,
                        )
                    except (SchemaValidationError, SemanticValidationError) as error:
                        last_error = str(error)
                        if (
                            rounds < request.limits.max_rounds
                            and repairs < request.limits.max_repairs
                        ):
                            repairs += 1
                            if bounded and isinstance(error, SummaryValidationError):
                                patch = NumberRepair.prepare(
                                    decision.output, error.number_fields, request.envelope.payload
                                )
                                if patch:
                                    last_error += (
                                        " 仅修正标记字段中的错误句。"
                                        "保持小节顺序、其他句子和引用编号不变。"
                                    )
                                elif error.number_fields:
                                    last_error += (
                                        " 摘要或正文还缺少重点主题的直接依据，请一并修复。"
                                    )
                            messages = _repair_messages(
                                messages,
                                chat.response.content,
                                last_error,
                            )
                            continue
                        raise
                    # 模型循环至此已结束，仅剩本地持久化，仍受数据库和租约约束。
                    deadline.reschedule(None)
                    final_state = AgentRunState.PARTIAL if cost_unknown else AgentRunState.VALIDATED
                    # 仅真实单请求总结在同一事务提交运行终态与经过业务复核的检查点。
                    sealed = (
                        seal_summary is not None
                        and request.task_code == "PT-010"
                        and not simulated_cost
                        and not cost_unknown
                        and bool(reservation_ids)
                        and await seal_summary(run_id, tuple(reservation_ids), validated_output)
                    )
                    if not sealed:
                        await self._finish_run(run_id, final_state)
                    return _outcome(
                        AgentOutcomeKind.PARTIAL if cost_unknown else AgentOutcomeKind.VALIDATED,
                        run_id,
                        rounds,
                        tool_calls,
                        usage,
                        compiled,
                        reservation_ids,
                        tool_call_ids,
                        repairs,
                        simulated_cost,
                        cost_unknown,
                        output=validated_output,
                        schema_id=compiled.schema_id,
                        limitations=(("费用状态未知，正式发布前必须对账",) if cost_unknown else ()),
                    )
                raise AgentLimitExceeded("agent round limit exceeded")
        except TaskSuperseded as error:
            # _chat_with_budget 已释放尚未发出的预留。此前已返回且结算的轮次
            # 不能随输入作废而抹掉，未知费用仍走 AgentUnknownExternalEffect。
            await self._finish_run(run_id, AgentRunState.CANCELLED)
            if reservation_ids and not simulated_cost:
                raise TaskSuperseded(str(error), confirmed=True) from error
            raise
        except BudgetAdmissionRejected as error:
            await self._finish_run(run_id, AgentRunState.WAITING_BUDGET)
            return _outcome(
                AgentOutcomeKind.WAITING_BUDGET,
                run_id,
                rounds,
                tool_calls,
                usage,
                compiled,
                reservation_ids,
                tool_call_ids,
                repairs,
                simulated_cost,
                cost_unknown,
                reason=str(error),
            )
        except ToolBudgetRejected as error:
            await self._finish_run(run_id, AgentRunState.WAITING_BUDGET)
            return _outcome(
                AgentOutcomeKind.WAITING_BUDGET,
                run_id,
                rounds,
                tool_calls,
                usage,
                compiled,
                reservation_ids,
                tool_call_ids,
                repairs,
                simulated_cost,
                cost_unknown,
                reason=str(error),
            )
        except AgentCancelled as error:
            await self._finish_run(run_id, AgentRunState.CANCELLED)
            return _outcome(
                AgentOutcomeKind.CANCELLED,
                run_id,
                rounds,
                tool_calls,
                usage,
                compiled,
                reservation_ids,
                tool_call_ids,
                repairs,
                simulated_cost,
                cost_unknown,
                reason=str(error),
            )
        except AgentUnknownExternalEffect as error:
            await self._finish_run(run_id, AgentRunState.UNKNOWN_EXTERNAL)
            return _outcome(
                AgentOutcomeKind.UNKNOWN_EXTERNAL,
                run_id,
                rounds,
                tool_calls,
                usage,
                compiled,
                reservation_ids,
                tool_call_ids,
                repairs,
                simulated_cost,
                True,
                reason=str(error),
            )
        except ProviderCallError as error:
            state = AgentRunState.RETRYABLE_FAILURE if error.retryable else AgentRunState.FAILED
            await self._finish_run(run_id, state)
            kind = (
                AgentOutcomeKind.RETRYABLE_FAILURE if error.retryable else AgentOutcomeKind.FAILURE
            )
            return _outcome(
                kind,
                run_id,
                rounds,
                tool_calls,
                usage,
                compiled,
                reservation_ids,
                tool_call_ids,
                repairs,
                simulated_cost,
                cost_unknown,
                reason=f"{error.code}: {error}",
                retry_after_seconds=error.retry_after_seconds,
            )
        except (SchemaValidationError, SemanticValidationError, AgentLimitExceeded) as error:
            await self._finish_run(run_id, AgentRunState.FAILED)
            failed = _outcome(
                AgentOutcomeKind.FAILURE,
                run_id,
                rounds,
                tool_calls,
                usage,
                compiled,
                reservation_ids,
                tool_call_ids,
                repairs,
                simulated_cost,
                cost_unknown,
                reason=_validation_reason(error)
                if registration.provider_name == "deepseek"
                else str(error),
            )
            if (
                isinstance(error, ChapterOmission)
                and request.task_code == "PT-010"
                and request.extra_metadata.get("request_profile") == "chapter_page"
                and claim.input_manifest.get("runtime_handler") == "live.analysis"
                and rounds == request.limits.max_rounds
                and repairs == 1
                and not simulated_cost
                and not cost_unknown
            ):
                return IncompleteChapter(**failed.model_dump(), candidate=error.candidate)
            return failed
        except TimeoutError:
            await self._finish_run(run_id, AgentRunState.UNKNOWN_EXTERNAL)
            return _outcome(
                AgentOutcomeKind.UNKNOWN_EXTERNAL,
                run_id,
                rounds,
                tool_calls,
                usage,
                compiled,
                reservation_ids,
                tool_call_ids,
                repairs,
                simulated_cost,
                True,
                reason="agent deadline expired while an external call may have been in flight",
            )

    async def _create_run(
        self,
        *,
        request: AgentRequest,
        claim: ClaimedAttempt,
        compiled: CompiledPrompt,
        provider_snapshot: dict[str, Any],
    ) -> uuid.UUID:
        envelope_hash = canonical_sha256(request.envelope.model_dump(mode="json"))
        input_manifest = {
            "schema_version": "1",
            "task_attempt_id": str(claim.attempt_id),
            "fence": claim.fence,
            "task_code": request.task_code,
            "mode": request.mode.value,
            "as_of": request.envelope.as_of.isoformat(),
            "knowledge_cutoff": (
                request.envelope.knowledge_cutoff.isoformat()
                if request.envelope.knowledge_cutoff is not None
                else None
            ),
            "envelope_hash": envelope_hash,
            "prompt_version_ids": [str(item) for item in compiled.prompt_version_ids],
            "prompt_hashes": list(compiled.prompt_hashes),
            "host_safety_hash": compiled.host_safety_hash,
            "schema_id": compiled.schema_id,
            "schema_hash": compiled.schema_hash,
            "compiler_version": compiled.compiler_version,
            "model_snapshot": provider_snapshot,
            "limits": request.limits.model_dump(mode="json"),
            "approvals": {
                "task_allowed_tools": sorted(request.approvals.task_allowed_tools),
                "planning_tools": sorted(request.approvals.planning_tools),
                "user_authorized_tools": sorted(request.approvals.user_authorized_tools),
                "provider_capabilities": sorted(request.approvals.provider_capabilities),
            },
            "input_version_ids": [str(item) for item in request.input_version_ids],
            "base_version_ref": request.base_version_ref,
            "program_outcome": request.program_outcome,
            "anchors": {
                "count": len(request.envelope.anchors),
                "hashes": [
                    canonical_sha256(item.model_dump(mode="json"))
                    for item in request.envelope.anchors
                ],
            },
            "evidence": {
                "count": len(request.envelope.evidence),
                "hashes": [
                    canonical_sha256(item.model_dump(mode="json"))
                    for item in request.envelope.evidence
                ],
            },
        }
        # 仅保留还原所需的窗口水位与提纲，逐字稿仍从业务版本读取。
        if claim.input_manifest.get("runtime_handler") == "live.analysis":
            data = request.envelope.payload
            if request.task_code == "PT-003":
                input_manifest["analysis_watermark"] = data["watermark"]
            if request.task_code == "PT-010" and "final_transcript" in data:
                # 最终逐字稿继续从冻结业务版本读取，跨模型复核时在内存中重建；
                # 这里只记录输入代次，避免把同一份长文永久重复写入运行清单。
                input_manifest["final_transcript_version"] = "adopted-v1"
            if request.task_code == "PT-010" and not compact_summary_refs(data):
                input_manifest["analysis_payload"] = {
                    k: v
                    for k, v in data.items()
                    if k not in ("coverage", "corrections", "final_transcript")
                }
            if request.task_code == "PT-010" and compact_summary_refs(data):
                refs = {a.ref: a.location["original_ref"] for a in request.envelope.anchors}
                input_manifest["analysis_payload"] = {
                    **{
                        k: v
                        for k, v in data.items()
                        if k not in ("timeline", "coverage", "corrections", "final_transcript")
                    },
                    "timeline": [
                        {
                            "heading": e["heading"],
                            "anchor_refs": [refs[r] for r in e["anchor_refs"]],
                        }
                        for e in data["timeline"]
                    ],
                }
        raw_provider_config_id = provider_snapshot.get("provider_config_id")
        provider_config_id = (
            uuid.UUID(str(raw_provider_config_id)) if raw_provider_config_id is not None else None
        )
        async with UnitOfWork(self.database.session_factory) as uow:
            if snapshot := await glossary_snapshot(uow.session, request):
                input_manifest["glossary_hashes"] = snapshot
            run = AgentRun(
                task_attempt_id=claim.attempt_id,
                provider_config_id=provider_config_id,
                agent_kind=request.task_code,
                model_snapshot=provider_snapshot,
                compiled_prompt="\n\n".join(
                    message.content for message in compiled.messages if message.trust == "trusted"
                ),
                input_manifest=input_manifest,
                state=AgentRunState.RUNNING.value,
            )
            uow.session.add(run)
            await uow.session.flush()
            for position, prompt_version_id in enumerate(compiled.prompt_version_ids):
                uow.session.add(
                    AgentPromptVersion(
                        agent_run_id=run.id,
                        prompt_version_id=prompt_version_id,
                        position=position,
                    )
                )
            await uow.flush()
            await uow.commit()
            return run.id

    @local_transaction
    async def _finish_run(self, run_id: uuid.UUID, state: AgentRunState) -> None:
        async with UnitOfWork(self.database.session_factory) as uow:
            run = await uow.session.scalar(
                select(AgentRun).where(AgentRun.id == run_id).with_for_update()
            )
            # 失租恢复可能已关闭本次运行。回执另行核账，迟到结果不能改写终态和结束时间。
            if run is None or run.state != AgentRunState.RUNNING.value:
                return
            run.state = state.value
            run.finished_at = datetime.now(UTC)
            await uow.commit()

    async def _chat_with_budget(
        self,
        *,
        request: AgentRequest,
        thinking: bool,
        run_id: uuid.UUID,
        call_no: int,
        messages: list[ChatMessage],
        compiled: CompiledPrompt,
        fake_output: dict[str, Any] | str | None,
        authority_check: AuthorityCheck,
        before_send: AuthorityCheck,
        routed_scene: bool = False,
    ) -> _ChatCall:
        schema = self.resources.schema_by_id(compiled.schema_id)
        metadata: dict[str, Any] = {}
        registration = self.providers.registration_for_role(request.model_role)
        if registration.provider_name == "fake" and fake_output is not None:
            metadata["fake_chat_output"] = fake_output
        chat_request = ChatRequest(
            thinking=thinking,
            request_key=f"{run_id}:chat:{call_no}",
            model_id=registration.model_id,
            messages=tuple(messages),
            response_schema=schema,
            max_output_tokens=request.limits.max_output_tokens,
            timeout_seconds=(
                request.limits.deadline_seconds
                if routed_scene
                else min(
                    request.limits.deadline_seconds,
                    self.resources.models.limits.get(
                        request.model_role,
                        self.resources.models.limits.get(
                            "answer",
                            next(iter(self.resources.models.limits.values())),
                        ),
                    ).deadline_seconds,
                )
            ),
            metadata=metadata,
        )
        approximate_input = _approximate_tokens(chat_request.messages)
        if approximate_input > request.limits.max_input_tokens:
            raise AgentLimitExceeded("agent input token limit exceeded")
        try:
            estimate = self.providers.estimate_chat(chat_request, role=request.model_role)
        except ProviderPriceUnknown as error:
            raise BudgetAdmissionRejected(str(error)) from error
        prompt_snapshot = PromptRequestSnapshot(
            messages=chat_request.messages,
            messages_hash=canonical_sha256(
                [message.model_dump(mode="json") for message in chat_request.messages]
            ),
        )
        reservation = await self.budgets.reserve(
            request_key=chat_request.request_key,
            amount=estimate.amount,
            agent_run_id=run_id,
            correction_content_cap=request.correction_content_cap,
            reading_content_cap=request.reading_content_cap,
            analysis_content_cap=request.analysis_content_cap,
            prompt_snapshot=prompt_snapshot.model_dump(mode="json"),
        )
        if isinstance(reservation, BudgetWaiting):
            if reservation.reason.startswith(("account_", "creator_", "system_")):
                raise BudgetAdmissionRejected(reservation.reason)
            raise BudgetAdmissionRejected(
                f"budget waiting: day={reservation.day_available}, "
                f"month={reservation.month_available}, requested={reservation.requested_amount}"
            )
        await self.budgets.mark_submitted(reservation.id)
        try:
            await authority_check()
            await before_send()
        except Exception:
            await self.budgets.release_confirmed_not_sent(reservation.id)
            raise
        try:
            response = await self.providers.chat(chat_request, role=request.model_role)
        except asyncio.CancelledError:
            await self.budgets.mark_unknown(reservation.id)
            raise
        except ProviderCallError as error:
            if error.stage == FailureStage.BEFORE_SEND:
                await self.budgets.release_confirmed_not_sent(reservation.id)
            else:
                await self.budgets.mark_unknown(reservation.id)
                raise AgentUnknownExternalEffect(
                    f"{error.code}: external response is unknown and must be reconciled"
                ) from error
            raise
        except Exception:
            await self.budgets.mark_unknown(reservation.id)
            raise
        if response.actual_cost is None:
            await self.budgets.mark_unknown(reservation.id)
            return _ChatCall(
                response=response,
                reservation_id=reservation.id,
                simulated_cost=response.simulated,
                cost_unknown=True,
            )
        if response.cost_currency != estimate.currency:
            await self.budgets.mark_unknown(reservation.id)
            return _ChatCall(
                response=response,
                reservation_id=reservation.id,
                simulated_cost=response.simulated,
                cost_unknown=True,
            )
        usage_payload: dict[str, object] = {
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
            "model_version": response.model_version,
            "response_sha256": hashlib.sha256(
                response.content.encode("utf-8", errors="surrogatepass")
            ).hexdigest(),
            "response_bytes": len(response.content.encode("utf-8", errors="surrogatepass")),
            "finish_reason": response.finish_reason,
        }
        if response.usage.cache_hit_input_tokens is not None:
            usage_payload["cache_hit_input_tokens"] = response.usage.cache_hit_input_tokens
        if response.usage.cache_miss_input_tokens is not None:
            usage_payload["cache_miss_input_tokens"] = response.usage.cache_miss_input_tokens
        # 已取得响应后，外层超时也必须等本地结算退出，不能留下脱管的后台写入。
        settlement = asyncio.ensure_future(
            self.budgets.settle(
                reservation.id,
                actual_amount=response.actual_cost,
                provider=registration.provider_name,
                provider_request_id=response.provider_request_id,
                pricing_snapshot={
                    **response.pricing_snapshot,
                    "request_hash": canonical_sha256(chat_request.model_dump(mode="json")),
                    "prompt_version_ids": [str(item) for item in compiled.prompt_version_ids],
                },
                usage=usage_payload,
                simulated=response.simulated,
                quality="estimated" if response.simulated else response.cost_quality,
            )
        )
        try:
            await asyncio.shield(settlement)
        except asyncio.CancelledError:
            await settlement
            raise
        return _ChatCall(
            response=response,
            reservation_id=reservation.id,
            simulated_cost=response.simulated,
            cost_unknown=False,
        )

    async def _execute_tool(
        self,
        *,
        request: AgentRequest,
        claim: ClaimedAttempt,
        run_id: uuid.UUID,
        call_no: int,
        name: str,
        arguments: dict[str, Any],
    ) -> tuple[ToolResultEnvelope, uuid.UUID, BudgetReservation | None, bool]:
        try:
            tool = self.resources.tool(name)
        except Exception:
            tool_call_id = await self._create_tool_call(
                run_id,
                call_no,
                tool_name=name,
                tool_version="unknown",
                arguments=arguments,
            )
            result = _tool_denied(name, tool_call_id, "TOOL_NOT_REGISTERED")
            await self._finish_tool_call(tool_call_id, ToolCallState.DENIED, result)
            return result, tool_call_id, None, False
        tool_call_id = await self._create_tool_call(
            run_id,
            call_no,
            tool_name=name,
            tool_version=tool.version,
            arguments=arguments,
        )
        context = _tool_context(request, run_id, tool_call_id)
        try:
            self.tools.authorize(
                name=name,
                arguments=arguments,
                context=context,
                budget_available=True,
            )
        except Exception as error:
            result = _tool_denied(name, tool_call_id, _safe_error(error))
            await self._finish_tool_call(tool_call_id, ToolCallState.DENIED, result)
            return result, tool_call_id, None, False
        estimate = None
        if tool.paid is not False:
            try:
                estimate = self.tools.estimate(name=name, arguments=arguments)
            except ProviderPriceUnknown:
                estimate = None
            if estimate is None:
                result = _tool_denied(name, tool_call_id, "TOOL_PRICE_UNKNOWN")
                await self._finish_tool_call(tool_call_id, ToolCallState.DENIED, result)
                return result, tool_call_id, None, True
        reservation: BudgetReservation | None = None
        if estimate is not None and tool.paid is not False:
            budget_result = await self.budgets.reserve(
                request_key=f"{run_id}:tool:{call_no}",
                amount=estimate.amount,
                agent_run_id=run_id,
                tool_call_id=tool_call_id,
            )
            if isinstance(budget_result, BudgetWaiting):
                result = _tool_denied(name, tool_call_id, "TOOL_BUDGET_WAITING")
                await self._finish_tool_call(tool_call_id, ToolCallState.DENIED, result)
                raise ToolBudgetRejected(
                    f"tool budget waiting: day={budget_result.day_available}, "
                    f"month={budget_result.month_available}"
                )
            reservation = budget_result
            await self.budgets.mark_submitted(reservation.id)
        try:
            async with asyncio.timeout(tool.timeout_seconds):
                result = await self.tools.execute(name=name, arguments=arguments, context=context)
        except asyncio.CancelledError:
            if reservation is not None:
                await self.budgets.mark_unknown(reservation.id)
                await self._finish_tool_call(
                    tool_call_id, ToolCallState.UNKNOWN, _unknown_tool(name, tool_call_id)
                )
            raise
        except Exception as error:
            if isinstance(error, ProviderCallError) and error.stage == FailureStage.BEFORE_SEND:
                if reservation is not None:
                    await self.budgets.release_confirmed_not_sent(reservation.id)
                await self._finish_tool_call(
                    tool_call_id,
                    ToolCallState.FAILED,
                    ToolResultEnvelope(
                        status="error",
                        tool_name=name,
                        request_ref=f"tool-{tool_call_id}",
                        data=None,
                        limitations=(_safe_error(error),),
                        retryable=error.retryable,
                    ),
                )
                raise
            if reservation is not None or isinstance(error, TimeoutError):
                result = _unknown_tool(name, tool_call_id)
            else:
                result = ToolResultEnvelope(
                    status="error",
                    tool_name=name,
                    request_ref=f"tool-{tool_call_id}",
                    data=None,
                    limitations=(_safe_error(error),),
                    retryable=False,
                )
        if reservation is not None and result.status == "unknown":
            await self.budgets.mark_unknown(reservation.id)
            result = _unknown_tool(name, tool_call_id)
        elif reservation is not None and estimate is not None:
            await self.budgets.settle(
                reservation.id,
                actual_amount=estimate.amount,
                provider="fake-tool",
                provider_request_id=f"fake-tool-{tool_call_id}",
                pricing_snapshot={
                    **estimate.pricing_snapshot,
                    "request_hash": canonical_sha256({"name": name, "arguments": arguments}),
                },
                usage={"tool_name": name, "status": result.status},
                simulated=estimate.simulated,
                quality="estimated" if estimate.simulated else "reported",
            )
        await self._finish_tool_call(
            tool_call_id,
            _tool_state(result.status),
            result,
        )
        return result, tool_call_id, reservation, result.status == "unknown"

    async def _create_tool_call(
        self,
        run_id: uuid.UUID,
        call_no: int,
        *,
        tool_name: str,
        tool_version: str,
        arguments: dict[str, Any],
    ) -> uuid.UUID:
        async with UnitOfWork(self.database.session_factory) as uow:
            tool_call = ToolCall(
                agent_run_id=run_id,
                call_no=call_no,
                tool_name=tool_name,
                tool_version=tool_version,
                arguments=arguments,
                state=ToolCallState.RUNNING.value,
            )
            uow.session.add(tool_call)
            await uow.flush()
            tool_call_id = tool_call.id
            await uow.commit()
            return tool_call_id

    async def _finish_tool_call(
        self,
        tool_call_id: uuid.UUID,
        state: ToolCallState,
        result: ToolResultEnvelope,
    ) -> None:
        async with UnitOfWork(self.database.session_factory) as uow:
            tool_call = await uow.session.scalar(
                select(ToolCall).where(ToolCall.id == tool_call_id).with_for_update()
            )
            if tool_call is None:
                return
            tool_call.state = state.value
            tool_call.result = result.model_dump(mode="json")
            tool_call.finished_at = datetime.now(UTC)
            await uow.commit()


def _initial_messages(compiled: CompiledPrompt) -> list[ChatMessage]:
    system = compiled.messages[0]
    data = compiled.messages[-1]
    return [
        ChatMessage(role="system", content=system.content),
        ChatMessage(role="system", content=DECISION_PROTOCOL),
        ChatMessage(role="user", content=data.content),
    ]


def _repair_messages(
    messages: list[ChatMessage],
    invalid_content: str,
    error: str,
) -> list[ChatMessage]:
    return [
        *messages,
        ChatMessage(role="assistant", content=invalid_content[:12_000]),
        ChatMessage(
            role="system",
            content=f"{REPAIR_PROTOCOL}\n校验错误：{error[:4000]}",
        ),
    ]


def _validation_reason(error: Exception) -> str:
    # 保持既有截断和校对引用分支可辨识，不透传供应商返回的正文或输入。
    if isinstance(error, AgentLimitExceeded):
        return "模型执行达到限制"
    if isinstance(error, ChapterOmission):
        return "SUMMARY_CITATIONS_MISSING"
    if isinstance(error, SummaryValidationError) and error.locations:
        return "MODEL_SEMANTIC: " + ",".join(error.locations)
    if isinstance(error, SemanticValidationError):
        return "MODEL_SEMANTIC: unknown_ref" if "unknown_ref" in str(error) else "MODEL_SEMANTIC"
    if str(error).startswith("provider finish_reason="):
        return str(error).partition(";")[0]
    if str(error).startswith("agent decision is invalid"):
        if isinstance(error.__cause__, StrictJSONError):
            return "agent decision is invalid: invalid_json"
        return "agent decision is invalid: invalid_schema"
    return "MODEL_SCHEMA"


def _parse_decision(raw: str) -> AgentDecision:
    from finintel.ai.strict_json import parse_strict_json

    try:
        value = parse_strict_json(raw)
        return AgentDecision.model_validate(value)
    except (ValidationError, ValueError, StrictJSONError) as error:
        raise SchemaValidationError(f"agent decision is invalid: {error}") from error


def _tool_context(
    request: AgentRequest,
    run_id: uuid.UUID,
    tool_call_id: uuid.UUID,
) -> ToolRunContext:
    payload_refs: dict[str, set[str]] = {}
    for key, value in request.envelope.payload.items():
        if key.endswith("_ref") or key.endswith("_refs"):
            payload_refs.setdefault(key, set()).update(_strings_under_ref_keys(value))
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    for child_key, child_value in item.items():
                        if child_key.endswith("_ref") or child_key.endswith("_refs"):
                            payload_refs.setdefault(child_key, set()).update(
                                _strings_under_ref_keys(child_value)
                            )
    all_payload_refs = frozenset(value for values in payload_refs.values() for value in values)
    ref_values: dict[str, Any] = {anchor.ref: anchor.text for anchor in request.envelope.anchors}
    ref_values.update({item.ref: item.text for item in request.envelope.evidence})
    ref_values.update({item.ref: item.name for item in request.envelope.entities})
    extra_ref_values = request.extra_metadata.get("ref_values", {})
    if isinstance(extra_ref_values, dict):
        ref_values.update(extra_ref_values)
    raw_source_bodies = request.extra_metadata.get("source_bodies", {})
    source_bodies = (
        {str(key): str(value) for key, value in raw_source_bodies.items()}
        if isinstance(raw_source_bodies, dict)
        else {}
    )
    version_refs = payload_refs.get("version_ref", set()) | payload_refs.get("version_refs", set())
    if request.base_version_ref is not None:
        version_refs.add(request.base_version_ref)
    return ToolRunContext(
        agent_run_id=run_id,
        tool_call_id=tool_call_id,
        mode=request.mode,
        approvals=request.approvals,
        anchor_refs=frozenset(anchor.ref for anchor in request.envelope.anchors),
        evidence_refs=frozenset(item.ref for item in request.envelope.evidence),
        entity_refs=frozenset(item.ref for item in request.envelope.entities),
        version_refs=frozenset(version_refs),
        source_refs=frozenset(
            payload_refs.get("source_refs", set())
            | payload_refs.get("source_ref", set())
            | set(source_bodies)
        ),
        data_refs=all_payload_refs
        | frozenset(anchor.ref for anchor in request.envelope.anchors)
        | frozenset(item.ref for item in request.envelope.evidence),
        claim_refs=frozenset(payload_refs.get("claim_refs", set())),
        prediction_refs=frozenset(payload_refs.get("prediction_refs", set())),
        rule_refs=frozenset(payload_refs.get("rule_refs", set())),
        ref_values=ref_values,
        source_bodies=source_bodies,
    )


def _strings_under_ref_keys(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, list):
        return {item for child in value for item in _strings_under_ref_keys(child)}
    if isinstance(value, dict):
        return {
            item
            for key, child in value.items()
            if key.endswith("_ref") or key.endswith("_refs")
            for item in _strings_under_ref_keys(child)
        }
    return set()


def _tool_denied(name: str, tool_call_id: uuid.UUID, reason: str) -> ToolResultEnvelope:
    return ToolResultEnvelope(
        status="denied",
        tool_name=name,
        request_ref=f"tool-{tool_call_id}",
        evidence_refs=(),
        data={"code": reason},
        limitations=(reason,),
        retryable=reason in {"TOOL_BUDGET_WAITING", "TOOL_CAPABILITY_UNAVAILABLE"},
    )


def _unknown_tool(name: str, call_id: uuid.UUID) -> ToolResultEnvelope:
    return ToolResultEnvelope(
        status="unknown",
        tool_name=name,
        request_ref=f"tool-{call_id}",
        data=None,
        limitations=("tool outcome is unknown",),
        retryable=False,
    )


def _tool_state(status: str) -> ToolCallState:
    return {
        "ok": ToolCallState.SUCCEEDED,
        "partial": ToolCallState.PARTIAL,
        "no_data": ToolCallState.NO_DATA,
        "denied": ToolCallState.DENIED,
        "rate_limited": ToolCallState.RATE_LIMITED,
        "error": ToolCallState.FAILED,
        "unknown": ToolCallState.UNKNOWN,
    }[status]


def _merge_usage(left: ProviderUsage, right: ProviderUsage) -> ProviderUsage:
    return ProviderUsage(
        input_tokens=left.input_tokens + right.input_tokens,
        output_tokens=left.output_tokens + right.output_tokens,
        audio_seconds=left.audio_seconds + right.audio_seconds,
        pages=left.pages + right.pages,
        requests=left.requests + right.requests,
    )


def _approximate_tokens(messages: tuple[ChatMessage, ...]) -> int:
    total_bytes = sum(len(message.content.encode()) for message in messages)
    return max(1, math.ceil(total_bytes / 4))


def _safe_error(error: Exception) -> str:
    code = getattr(error, "code", type(error).__name__)
    return str(code)


def _trace(
    run_id: uuid.UUID,
    rounds: int,
    tool_calls: int,
    usage: ProviderUsage,
    compiled: CompiledPrompt,
    reservation_ids: list[uuid.UUID],
    tool_call_ids: list[uuid.UUID],
    repairs: int,
    simulated_cost: bool,
    cost_unknown: bool,
) -> AgentTrace:
    return AgentTrace(
        agent_run_id=run_id,
        rounds=rounds,
        tool_calls=tool_calls,
        token_usage=usage,
        prompt_version_ids=compiled.prompt_version_ids,
        reservation_ids=tuple(reservation_ids),
        tool_call_ids=tuple(tool_call_ids),
        repair_attempts=repairs,
        simulated_cost=simulated_cost,
        cost_unknown=cost_unknown,
    )


def _outcome(
    kind: AgentOutcomeKind,
    run_id: uuid.UUID,
    rounds: int,
    tool_calls: int,
    usage: ProviderUsage,
    compiled: CompiledPrompt,
    reservation_ids: list[uuid.UUID],
    tool_call_ids: list[uuid.UUID],
    repairs: int,
    simulated_cost: bool,
    cost_unknown: bool,
    *,
    output: dict[str, Any] | None = None,
    schema_id: str | None = None,
    reason: str | None = None,
    limitations: tuple[str, ...] = (),
    retry_after_seconds: float | None = None,
) -> AgentRunOutcome:
    return AgentRunOutcome(
        retry_after_seconds=retry_after_seconds,
        kind=kind,
        trace=_trace(
            run_id,
            rounds,
            tool_calls,
            usage,
            compiled,
            reservation_ids,
            tool_call_ids,
            repairs,
            simulated_cost,
            cost_unknown,
        ),
        output=output,
        schema_id=schema_id,
        reason=reason,
        limitations=limitations,
    )


async def _noop_authority() -> None:
    return None


__all__ = ["AgentRuntime", "AuthorityCheck", "IncompleteChapter"]
