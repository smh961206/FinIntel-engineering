from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker

from finintel.db.models import Task
from finintel.live_policy import STAGES
from finintel.runtime.config import load_runtime_config
from finintel.runtime.errors import RerunNotAllowed, TaskSuperseded
from finintel.runtime.events import format_reset, format_sse_event
from finintel.runtime.models import (
    EVENT_PAYLOAD_TYPES,
    EventEnvelope,
    EventTopic,
    ResetReason,
)
from finintel.runtime.service import (
    ClaimedAttempt,
    HeartbeatResult,
    TaskDraft,
    TaskRuntime,
)
from finintel.runtime.states import (
    TASK_STATES,
    TASK_TERMINAL_STATES,
    TASK_TRANSITIONS,
    TaskControl,
    TaskState,
    ensure_task_transition,
)
from finintel.runtime.worker import (
    ExecutionContext,
    ExecutionOutcome,
    LeaseGuard,
    TaskWorker,
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def test_task_state_machine_matches_versioned_configuration() -> None:
    raw = yaml.safe_load((_repo_root() / "config" / "runtime" / "task-states.yaml").read_text())
    configured_states = {TaskState(value) for value in raw["states"]}
    configured_terminal = {TaskState(value) for value in raw["terminal"]}
    configured_transitions = {
        TaskState(source): frozenset(TaskState(target) for target in targets)
        for source, targets in raw["transitions"].items()
    }

    assert configured_states == set(TASK_STATES)
    assert configured_terminal == set(TASK_TERMINAL_STATES)
    assert configured_transitions == dict(TASK_TRANSITIONS)
    assert ensure_task_transition(TaskState.RUNNING, TaskState.RETRY_WAITING) is (
        TaskState.RETRY_WAITING
    )


def test_approved_dag_catalog_loads_all_workflows_and_event_topics() -> None:
    runtime_config = load_runtime_config(_repo_root())
    schema = json.loads((_repo_root() / "schemas" / "events" / "event.schema.json").read_text())
    schema_topics = {item["properties"]["topic"]["const"] for item in schema["oneOf"]}

    assert len(runtime_config.dags.workflows) == 14
    assert len(runtime_config.queues.queues) == 8
    assert schema_topics == {topic.value for topic in EventTopic}
    assert set(EVENT_PAYLOAD_TYPES) == set(EventTopic)


def test_event_envelope_and_sse_frames_use_string_cursors_and_versioned_payload() -> None:
    task_id = uuid.uuid4()
    event = EventEnvelope.model_validate(
        {
            "schema_version": "1",
            "epoch": "00000000-0000-4000-8000-000000000001",
            "event_id": "101",
            "occurred_at": datetime(2026, 12, 13, 9, tzinfo=UTC),
            "object_id": str(task_id),
            "topic": "task.completed",
            "payload": {
                "task_id": str(task_id),
                "state": "SUCCESS",
                "attempt_no": 1,
                "progress": 1,
                "reason": None,
            },
        }
    )
    frame = format_sse_event(event)
    event_schema = json.loads(
        (_repo_root() / "schemas" / "events" / "event.schema.json").read_text()
    )

    assert frame.startswith("id: 101\nevent: task.completed\ndata: ")
    assert '"schema_version":"1"' in frame
    Draft202012Validator(
        event_schema,
        format_checker=FormatChecker(),
    ).validate(event.model_dump(mode="json"))
    assert format_reset(ResetReason.EPOCH_CHANGED) == (
        "event: stream.reset\n"
        'data: {"reason":"epoch_changed","snapshot_url":"/api/v1/snapshot"}\n\n'
    )


@pytest.mark.parametrize("kind", STAGES)
def test_generic_rerun_rejects_live_stages(kind: str) -> None:
    task = Task(id=uuid.uuid4(), kind=kind, state="SUCCESS")
    runtime = cast(
        TaskRuntime, SimpleNamespace(get_task=AsyncMock(return_value=SimpleNamespace(task=task)))
    )
    with pytest.raises(RerunNotAllowed, match="直播任务不支持手动重跑"):
        asyncio.run(
            TaskRuntime.rerun(runtime, task.id, stage=kind, use_latest_config=False, reason="test")
        )


def test_task_idempotency_key_is_canonical_and_rerun_sensitive() -> None:
    first = TaskDraft(
        kind="analysis",
        queue="batch_analysis",
        workflow_key="publication_video",
        workflow_version="0.5",
        scope_key="content-1",
        node_id="asr",
        semantic_inputs={"b": 2, "a": 1},
        config_signature="config-1",
    )
    reordered = TaskDraft(
        kind="analysis",
        queue="batch_analysis",
        workflow_key="publication_video",
        workflow_version="0.5",
        scope_key="content-1",
        node_id="asr",
        semantic_inputs={"a": 1, "b": 2},
        config_signature="config-1",
    )
    rerun = TaskDraft(
        kind="analysis",
        queue="batch_analysis",
        workflow_key="publication_video",
        workflow_version="0.5",
        scope_key="content-1",
        node_id="asr",
        semantic_inputs={"a": 1, "b": 2},
        config_signature="config-1",
        rerun_generation=1,
    )

    assert first.idempotency_key() == reordered.idempotency_key()
    assert first.idempotency_key() != rerun.idempotency_key()


def test_unknown_paid_task_needs_bound_approval_before_retry() -> None:
    task = Task(
        id=uuid.uuid4(),
        kind="live.summary",
        state="RETRY_WAITING",
        control_reason="unknown_external_side_effect",
        idempotency_key="fixture",
        result_manifest={"failure": {"side_effect_state": "unknown"}},
    )
    assert TaskRuntime.retry_approval_required(task)
    task.result_manifest = {**task.result_manifest, "resend_ledger_id": str(uuid.uuid4())}
    assert not TaskRuntime.retry_approval_required(task)

    asr = Task(
        id=uuid.uuid4(),
        kind="live_segment.asr",
        state="RETRY_WAITING",
        control_reason="unknown_external_side_effect",
        idempotency_key="fixture-asr",
        result_manifest={},
    )
    assert TaskRuntime.asr_resend_required(asr)
    asr.result_manifest = {"asr_resend_ledger_id": str(uuid.uuid4())}
    assert not TaskRuntime.asr_resend_required(asr)


def test_lease_guard_retries_transient_heartbeat_failure() -> None:
    class FlakyRuntime:
        def __init__(self) -> None:
            self.calls = 0

        async def heartbeat(
            self, claim: ClaimedAttempt, *, lease_seconds: float
        ) -> HeartbeatResult:
            self.calls += 1
            if self.calls == 1:
                raise ConnectionError("temporary database pool exhaustion")
            return HeartbeatResult(True, TaskControl.NONE, "ok")

    async def scenario() -> None:
        runtime = FlakyRuntime()
        claim = ClaimedAttempt(
            task_id=uuid.uuid4(),
            attempt_id=uuid.uuid4(),
            attempt_no=1,
            fence=1,
            dispatch_generation=1,
            worker_id="lease-retry",
            input_manifest={"external_side_effects": True},
            priority=0,
            queue="realtime_analysis",
        )
        guard = LeaseGuard(
            cast(Any, runtime),
            claim,
            heartbeat_seconds=0.02,
            lease_seconds=0.3,
        )
        async with guard:
            await asyncio.sleep(0.08)
            guard.check()
        assert runtime.calls >= 2

    asyncio.run(scenario())


def test_publication_failure_keeps_confirmed_external_effect() -> None:
    class PublishingHandler:
        async def execute(self, _context: ExecutionContext) -> ExecutionOutcome:
            async def publish(_db: Any, _task: Task) -> dict[str, object]:
                return {}

            return ExecutionOutcome(TaskState.SUCCESS, {}, publish=publish)

    class PublishingRuntime:
        def __init__(self, *, external: bool) -> None:
            self.external = external
            self.failure: dict[str, Any] = {}

        async def claim(
            self, *, task_id: uuid.UUID, dispatch_generation: int, worker_id: str
        ) -> ClaimedAttempt:
            return ClaimedAttempt(
                task_id=task_id,
                attempt_id=uuid.uuid4(),
                attempt_no=1,
                fence=1,
                dispatch_generation=dispatch_generation,
                worker_id=worker_id,
                input_manifest={
                    "runtime_handler": "stub-publication",
                    "external_side_effects": self.external,
                },
                priority=0,
                queue="realtime_analysis",
            )

        async def get_task(self, task_id: uuid.UUID) -> Any:
            return SimpleNamespace(task=SimpleNamespace(kind="stub.publication"))

        async def heartbeat(
            self, claim: ClaimedAttempt, *, lease_seconds: float
        ) -> HeartbeatResult:
            return HeartbeatResult(True, TaskControl.NONE, "ok")

        async def complete_attempt(self, _claim: ClaimedAttempt, **_kwargs: Any) -> Any:
            raise RuntimeError("OperationalError")

        async def fail_attempt(self, claim: ClaimedAttempt, **kwargs: Any) -> Any:
            self.failure = kwargs
            return SimpleNamespace(task=SimpleNamespace(state="FAILED"))

    async def scenario() -> None:
        limits = load_runtime_config(_repo_root()).queues.limits
        for external, expected in ((True, "confirmed"), (False, "none")):
            runtime = PublishingRuntime(external=external)
            worker = TaskWorker(
                cast(Any, runtime),
                limits=limits,
                handlers={"stub-publication": PublishingHandler()},
                heartbeat_seconds=0.05,
            )
            result = await worker.execute(
                task_id=uuid.uuid4(),
                dispatch_generation=1,
                worker_id="publication-test",
            )
            assert result == "failed:publication_failed"
            assert runtime.failure["side_effect_state"] == expected

    asyncio.run(scenario())


def test_superseded_publication_preserves_confirmed_external_effect() -> None:
    class SupersededHandler:
        async def execute(self, _context: ExecutionContext) -> ExecutionOutcome:
            return ExecutionOutcome(
                TaskState.SUCCESS,
                {"side_effect_state": "confirmed"},
                publish=None,
            )

    class SupersededRuntime:
        def __init__(self) -> None:
            self.cancelled: dict[str, Any] = {}

        async def claim(
            self, *, task_id: uuid.UUID, dispatch_generation: int, worker_id: str
        ) -> ClaimedAttempt:
            return ClaimedAttempt(
                task_id=task_id,
                attempt_id=uuid.uuid4(),
                attempt_no=1,
                fence=1,
                dispatch_generation=dispatch_generation,
                worker_id=worker_id,
                input_manifest={
                    "runtime_handler": "stub-superseded",
                    "external_side_effects": True,
                },
                priority=0,
                queue="realtime_analysis",
            )

        async def get_task(self, _task_id: uuid.UUID) -> Any:
            return SimpleNamespace(task=SimpleNamespace(kind="stub.superseded"))

        async def heartbeat(
            self, _claim: ClaimedAttempt, *, lease_seconds: float
        ) -> HeartbeatResult:
            return HeartbeatResult(True, TaskControl.NONE, "ok")

        async def complete_attempt(self, _claim: ClaimedAttempt, **_kwargs: Any) -> Any:
            raise TaskSuperseded("迟到结果已过期")

        async def cancel_superseded(self, _claim: ClaimedAttempt, **kwargs: Any) -> Any:
            self.cancelled = kwargs
            return SimpleNamespace(task=SimpleNamespace(state="CANCELLED"))

    async def scenario() -> None:
        runtime = SupersededRuntime()
        worker = TaskWorker(
            cast(Any, runtime),
            limits=load_runtime_config(_repo_root()).queues.limits,
            handlers={"stub-superseded": SupersededHandler()},
            heartbeat_seconds=0.05,
        )
        result = await worker.execute(
            task_id=uuid.uuid4(),
            dispatch_generation=1,
            worker_id="superseded-test",
        )

        assert result == "cancelled:CANCELLED"
        assert runtime.cancelled == {"reason": "迟到结果已过期", "side_effect_state": "confirmed"}

    asyncio.run(scenario())
