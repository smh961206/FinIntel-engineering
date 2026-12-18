"""离线 PT-003 输出应用。仅接收内部测试任务，不调用外部模型。"""

from uuid import UUID

from jsonschema import Draft202012Validator
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import AgentOutcomeKind
from finintel.ai.resources import AIResources, canonical_sha256
from finintel.ai.runtime import AgentRuntime
from finintel.db.models import Task
from finintel.runtime.service import TaskDraft
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError

from .delta import Batch, Gap
from .generation import prepare
from .persistence import publish
from .revision import freeze_inputs

__all__ = ["Batch", "Gap", "TimelineHandler", "freeze_inputs", "timeline_draft"]


def timeline_draft(content_id: UUID, batch: Batch) -> TaskDraft:
    data = batch.model_dump(mode="json")
    return TaskDraft(
        kind="timeline.delta",
        queue="realtime_analysis",
        workflow_key="live",
        workflow_version="1",
        scope_key=str(batch.session_id),
        node_id="timeline_delta",
        semantic_inputs={"batch_hash": canonical_sha256(data), "content_id": str(content_id)},
        config_signature="PT-003:1.0.0:offline-v1",
        content_id=content_id,
        handler="timeline.delta",
        input_manifest={"timeline_batch": data},
    )


class TimelineHandler:
    def __init__(self, resources: AIResources, runtime: AgentRuntime) -> None:
        self.runtime = runtime
        template = resources.manifest.template("PT-003")
        self.validator = Draft202012Validator(resources.schema(template.output_schema))

    def validate(self, context: ExecutionContext) -> Batch:
        try:
            batch = Batch.model_validate(context.manifest.get("timeline_batch"))
            if context.task_kind != "timeline.delta" or not self.validator.is_valid(batch.delta):
                raise ValueError("无效 PT-003 输出")
            return batch
        except (ValidationError, ValueError) as error:
            raise WorkerExecutionError(
                "INVALID_TIMELINE", "增量结构无效", retryable=False, side_effect_state="none"
            ) from error

    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        context.lease.check()
        batch = self.validate(context)
        try:
            request = await prepare(self.runtime, context, batch)
        except ValueError as error:
            raise WorkerExecutionError(
                "STALE_TIMELINE_INPUT",
                "时间轴输入已变化或不可用",
                retryable=False,
                side_effect_state="none",
            ) from error

        async def check() -> None:
            context.lease.check()

        result = await self.runtime.run(request, context.claim, authority_check=check)
        if result.kind == AgentOutcomeKind.WAITING_BUDGET:
            return ExecutionOutcome(TaskState.WAITING_BUDGET, {"wait_reason": "budget_waiting"})
        if (
            result.kind != AgentOutcomeKind.VALIDATED
            or not result.output
            or not result.trace.simulated_cost
        ):
            raise WorkerExecutionError(
                "TIMELINE_GENERATION_FAILED",
                "时间轴增量未通过校验",
                retryable=result.kind == AgentOutcomeKind.RETRYABLE_FAILURE,
                side_effect_state="unknown" if result.trace.cost_unknown else "none",
            )
        generated = batch.model_copy(update={"delta": result.output})

        async def promote(db: AsyncSession, task: Task) -> dict[str, object]:
            if task.content_id is None or task.input_manifest.get(
                "timeline_batch"
            ) != batch.model_dump(mode="json", exclude_unset=True):
                raise ValueError("时间轴任务输入不一致")
            key = await publish(
                db, generated, task.content_id, agent_run_id=result.trace.agent_run_id
            )
            return {"result_version_ids": [str(key)], "simulated": True}

        return ExecutionOutcome(state=TaskState.SUCCESS, result_manifest={}, publish=promote)
