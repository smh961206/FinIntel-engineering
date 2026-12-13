"""Versioned dynamic DAG materialization and selection semantics."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.invariants import task_and_outbox
from finintel.db.models import (
    Task,
    TaskDependency,
    WorkflowBarrier,
    WorkflowBarrierMember,
    WorkflowRun,
)
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork
from finintel.runtime.config import DagNodeDefinition, RuntimeConfig, WorkflowDefinition
from finintel.runtime.errors import InvalidTaskInput
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic, TaskPayload
from finintel.runtime.service import TaskDraft
from finintel.runtime.states import JoinPolicy, TaskState

DYNAMIC_SCOPES = frozenset(
    {
        "per_claim",
        "per_part",
        "per_segment",
        "per_selected_image",
        "per_image",
        "bounded_tool_loop",
    }
)


@dataclass(frozen=True, slots=True)
class ScopeChild:
    key: str
    semantic_inputs: dict[str, object] = field(default_factory=dict)
    input_manifest: dict[str, object] = field(default_factory=dict)
    depends_on_keys: dict[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class WorkflowStart:
    workflow_key: str
    scope_key: str
    input_manifest: dict[str, object]
    config_signature: str
    children: dict[str, tuple[ScopeChild, ...]] = field(default_factory=dict)
    revision: int = 1
    revision_of_run_id: uuid.UUID | None = None
    deadline_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class MaterializedWorkflow:
    workflow_run: WorkflowRun
    tasks: tuple[Task, ...]
    barriers: tuple[WorkflowBarrier, ...]


class WorkflowMaterializer:
    """Persist the complete child set before sealing and dispatching a DAG."""

    def __init__(
        self,
        database: Database,
        config: RuntimeConfig,
        *,
        events: DomainEventWriter | None = None,
    ) -> None:
        self.database = database
        self.config = config
        self.events = events or DomainEventWriter()

    async def start(self, request: WorkflowStart) -> MaterializedWorkflow:
        workflow = self.config.dags.workflow(request.workflow_key)
        run_key = self._run_key(request, workflow)
        existing = await self._existing(run_key)
        if existing is not None:
            return existing
        child_map = self._normalize_children(workflow, request.children)
        return await self._materialize(request, workflow, child_map, run_key)

    async def _materialize(
        self,
        request: WorkflowStart,
        workflow: WorkflowDefinition,
        child_map: dict[str, tuple[ScopeChild, ...]],
        run_key: str,
    ) -> MaterializedWorkflow:
        async with UnitOfWork(self.database.session_factory) as uow:
            if request.revision_of_run_id is not None:
                previous = await uow.session.get(WorkflowRun, request.revision_of_run_id)
                if previous is None:
                    raise InvalidTaskInput("previous workflow revision does not exist")
            run = WorkflowRun(
                workflow_key=request.workflow_key,
                workflow_version=self.config.dags.version,
                scope_key=request.scope_key,
                run_key=run_key,
                state="RUNNING",
                manifest={
                    **request.input_manifest,
                    "revision": request.revision,
                    "revision_of_run_id": (
                        None
                        if request.revision_of_run_id is None
                        else str(request.revision_of_run_id)
                    ),
                },
            )
            uow.session.add(run)
            await uow.session.flush()

            task_by_node_key: dict[tuple[str, str], Task] = {}
            for node in workflow.nodes:
                for child in child_map[node.id]:
                    draft = self._draft(
                        request,
                        workflow,
                        node,
                        child,
                        run.id,
                    )
                    task = Task(
                        id=uuid.uuid4(),
                        kind=f"{request.workflow_key}.{node.id}",
                        state=(
                            TaskState.SUCCESS.value
                            if is_noop_child(child)
                            else TaskState.PENDING.value
                        ),
                        idempotency_key=draft.idempotency_key(),
                        input_manifest={
                            **draft.manifest(),
                            **child.input_manifest,
                            "node_scope": node.scope,
                            "node_failure_policy": node.on_failure,
                        },
                        priority=self.config.queues.queues[node.queue].priority,
                        dispatch_generation=0,
                        workflow_key=request.workflow_key,
                        workflow_version=self.config.dags.version,
                        workflow_run_id=run.id,
                        deadline_at=(
                            None
                            if request.deadline_seconds is None
                            else datetime.now(UTC) + timedelta(seconds=request.deadline_seconds)
                        ),
                        progress=1 if is_noop_child(child) else None,
                        revision=1 if is_noop_child(child) else 0,
                    )
                    if is_noop_child(child):
                        task.result_manifest = {
                            "noop": True,
                            "optional_empty": True,
                            "result_version_ids": [],
                        }
                    uow.session.add(task)
                    task_by_node_key[(node.id, child.key)] = task
            await uow.session.flush()

            barriers: list[WorkflowBarrier] = []
            for node in workflow.nodes:
                for child in child_map[node.id]:
                    target = task_by_node_key[(node.id, child.key)]
                    dependency_tasks = self._dependency_tasks(
                        node,
                        child,
                        child_map,
                        task_by_node_key,
                    )
                    for dependency in dependency_tasks:
                        uow.session.add(
                            TaskDependency(
                                task_id=target.id,
                                depends_on_id=dependency.id,
                                join_policy=node.join.value,
                            )
                        )
                    if node.join == JoinPolicy.TERMINAL_AVAILABLE and len(dependency_tasks) > 1:
                        barrier = WorkflowBarrier(
                            workflow_run_id=run.id,
                            barrier_key=f"{node.id}:{child.key}:fanin",
                            sealed=True,
                            coverage_manifest={},
                            deadline_at=target.deadline_at,
                        )
                        uow.session.add(barrier)
                        await uow.session.flush()
                        barriers.append(barrier)
                        for position, dependency in enumerate(dependency_tasks):
                            uow.session.add(
                                WorkflowBarrierMember(
                                    barrier_id=barrier.id,
                                    workflow_run_id=run.id,
                                    task_id=dependency.id,
                                    position=position,
                                )
                            )
                        target.input_manifest = {
                            **target.input_manifest,
                            "fanin_barriers": [str(barrier.id)],
                        }
            await uow.session.flush()

            for node in workflow.nodes:
                for child in child_map[node.id]:
                    task = task_by_node_key[(node.id, child.key)]
                    has_dependencies = await uow.session.scalar(
                        select(func.count())
                        .select_from(TaskDependency)
                        .where(TaskDependency.task_id == task.id)
                    )
                    if has_dependencies:
                        task.state = TaskState.WAITING_DEPENDENCY.value
                        task.dispatch_generation = 0
                    elif not is_noop(task):
                        task.state = TaskState.QUEUED.value
                        task.dispatch_generation = 1
                        await task_and_outbox(
                            uow.session,
                            task=task,
                            topic="task.dispatch",
                            outbox_payload={
                                "task_id": str(task.id),
                                "dispatch_generation": 1,
                            },
                        )
                    await self._append_event(uow.session, task, "workflow_materialized")
            await uow.commit()
            return MaterializedWorkflow(
                workflow_run=run,
                tasks=tuple(task_by_node_key.values()),
                barriers=tuple(barriers),
            )

    def _normalize_children(
        self,
        workflow: WorkflowDefinition,
        supplied: dict[str, tuple[ScopeChild, ...]],
    ) -> dict[str, tuple[ScopeChild, ...]]:
        unknown_nodes = set(supplied) - {node.id for node in workflow.nodes}
        if unknown_nodes:
            raise InvalidTaskInput(f"children supplied for unknown nodes: {sorted(unknown_nodes)}")
        normalized: dict[str, tuple[ScopeChild, ...]] = {}
        for node in workflow.nodes:
            children = supplied.get(node.id)
            if children is None:
                if node.scope in DYNAMIC_SCOPES:
                    if node.on_failure in {"partial", "retry_cleanup"}:
                        normalized[node.id] = (
                            ScopeChild(
                                key="__noop__",
                                input_manifest={"noop": True, "optional_empty": True},
                            ),
                        )
                    else:
                        raise InvalidTaskInput(
                            f"required dynamic node {node.id} needs an explicit child set"
                        )
                else:
                    normalized[node.id] = (ScopeChild(key="once"),)
                continue
            if not children:
                if node.on_failure in {"partial", "retry_cleanup"}:
                    normalized[node.id] = (
                        ScopeChild(
                            key="__noop__",
                            input_manifest={"noop": True, "optional_empty": True},
                        ),
                    )
                else:
                    raise InvalidTaskInput(f"node {node.id} cannot have an empty required set")
                continue
            keys = [child.key for child in children]
            if len(set(keys)) != len(keys):
                raise InvalidTaskInput(f"node {node.id} child keys must be unique")
            normalized[node.id] = children
        return normalized

    def _dependency_tasks(
        self,
        node: DagNodeDefinition,
        child: ScopeChild,
        child_map: dict[str, tuple[ScopeChild, ...]],
        task_by_node_key: dict[tuple[str, str], Task],
    ) -> list[Task]:
        dependencies: list[Task] = []
        for required_node in node.requires:
            explicit = child.depends_on_keys.get(required_node)
            if explicit is None:
                keys = [item.key for item in child_map[required_node]]
            else:
                known = {item.key for item in child_map[required_node]}
                unknown = set(explicit) - known
                if unknown:
                    raise InvalidTaskInput(
                        f"node {node.id} references unknown {required_node} children: "
                        f"{sorted(unknown)}"
                    )
                keys = list(explicit)
            dependencies.extend(task_by_node_key[(required_node, key)] for key in keys)
        return dependencies

    def _draft(
        self,
        request: WorkflowStart,
        workflow: WorkflowDefinition,
        node: DagNodeDefinition,
        child: ScopeChild,
        workflow_run_id: uuid.UUID,
    ) -> TaskDraft:
        return TaskDraft(
            kind=f"{request.workflow_key}.{node.id}",
            queue=node.queue,
            workflow_key=request.workflow_key,
            workflow_version=self.config.dags.version,
            scope_key=request.scope_key,
            node_id=node.id,
            semantic_inputs={
                **request.input_manifest,
                **child.semantic_inputs,
                "child_key": child.key,
                "revision": request.revision,
            },
            config_signature=request.config_signature,
            input_manifest={
                **request.input_manifest,
                **(child.input_manifest if not is_noop_child(child) else {}),
            },
            workflow_run_id=workflow_run_id,
            external_side_effects=False,
            handler="fake",
        )

    async def _existing(self, run_key: str) -> MaterializedWorkflow | None:
        async with UnitOfWork(self.database.session_factory) as uow:
            run = await uow.session.scalar(
                select(WorkflowRun).where(WorkflowRun.run_key == run_key)
            )
            if run is None:
                await uow.commit()
                return None
            tasks = tuple(
                (
                    await uow.session.execute(
                        select(Task)
                        .where(Task.workflow_run_id == run.id)
                        .order_by(Task.created_at, Task.id)
                    )
                )
                .scalars()
                .all()
            )
            barriers = tuple(
                (
                    await uow.session.execute(
                        select(WorkflowBarrier).where(WorkflowBarrier.workflow_run_id == run.id)
                    )
                )
                .scalars()
                .all()
            )
            await uow.commit()
            return MaterializedWorkflow(workflow_run=run, tasks=tasks, barriers=barriers)

    def _run_key(self, request: WorkflowStart, workflow: WorkflowDefinition) -> str:
        canonical = json.dumps(
            {
                "workflow_key": request.workflow_key,
                "workflow_version": self.config.dags.version,
                "trigger": workflow.trigger,
                "scope_key": request.scope_key,
                "revision": request.revision,
                "config_signature": request.config_signature,
                "children": {
                    node_id: [
                        {
                            "key": child.key,
                            "semantic_inputs": child.semantic_inputs,
                            "depends_on_keys": child.depends_on_keys,
                        }
                        for child in children
                    ]
                    for node_id, children in request.children.items()
                },
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        return f"workflow-v1:{hashlib.sha256(canonical).hexdigest()}"

    async def _append_event(
        self,
        session: AsyncSession,
        task: Task,
        reason: str,
    ) -> None:
        payload = TaskPayload(
            task_id=task.id,
            state=TaskState(task.state),
            attempt_no=0,
            progress=None,
            reason=reason,
        )
        await self.events.append(
            session,
            topic=EventTopic.TASK_UPDATED,
            object_id=task.id,
            payload=payload.model_dump(mode="json"),
        )


def is_noop(task: Task) -> bool:
    return bool(task.input_manifest.get("noop", False))


def is_noop_child(child: ScopeChild) -> bool:
    return bool(child.input_manifest.get("noop", False))


__all__ = [
    "DYNAMIC_SCOPES",
    "MaterializedWorkflow",
    "ScopeChild",
    "WorkflowMaterializer",
    "WorkflowStart",
    "is_noop",
]
