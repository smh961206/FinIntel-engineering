"""Task, attempt, DAG and agent-run ORM models."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from finintel.db.base import (
    Base,
    JsonObject,
    UTCDateTime,
    UUIDType,
    created_at_column,
    empty_json_object,
    optional_datetime,
    uuid_primary_key,
)


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(
            "state IN ("
            "'PENDING','QUEUED','RUNNING','WAITING_DEPENDENCY','WAITING_BUDGET',"
            "'WAITING_AUTH','RETRY_WAITING','PARTIAL_SUCCESS','FAILED',"
            "'CANCELLED','SUCCESS'"
            ")",
            name="ck_task_state",
        ),
        CheckConstraint("dispatch_generation >= 0", name="ck_task_dispatch_generation"),
        CheckConstraint(
            "control IN ('none','pause_requested','paused','cancel_requested')",
            name="ck_task_control",
        ),
        CheckConstraint("progress BETWEEN 0 AND 1", name="ck_task_progress"),
        CheckConstraint("revision >= 0", name="ck_task_revision"),
        UniqueConstraint("id", "workflow_run_id", name="uq_tasks_id_workflow_run"),
        Index(
            "ix_tasks_ready",
            text("priority DESC"),
            "available_at",
            "id",
            postgresql_where=text("state IN ('PENDING','QUEUED','RETRY_WAITING')"),
        ),
        Index("ix_tasks_content", "content_id", text("created_at DESC")),
        Index("ix_tasks_wait", "state", "updated_at"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    content_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.contents.id")
    )
    state: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    input_manifest: Mapped[JsonObject] = empty_json_object()
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    available_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, server_default=text("now()")
    )
    created_at: Mapped[datetime] = created_at_column()

    dispatch_generation: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    control: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'none'"))
    control_reason: Mapped[str | None] = mapped_column(Text)
    progress: Mapped[Decimal | None] = mapped_column(Numeric(7, 6, asdecimal=True))
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    rerun_of_task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.tasks.id")
    )
    result_manifest: Mapped[JsonObject] = empty_json_object()
    workflow_key: Mapped[str | None] = mapped_column(Text)
    workflow_version: Mapped[str | None] = mapped_column(Text)
    deadline_at: Mapped[datetime | None] = optional_datetime()
    workflow_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.workflow_runs.id")
    )


class TaskDispatchGeneration(Base):
    __tablename__ = "task_dispatch_generations"
    __table_args__ = (
        CheckConstraint(
            "dispatch_generation >= 0",
            name="ck_dispatch_generation_nonnegative",
        ),
    )

    task_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.tasks.id"),
        primary_key=True,
    )
    dispatch_generation: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[datetime] = created_at_column()


class TaskAttempt(Base):
    __tablename__ = "task_attempts"
    __table_args__ = (
        UniqueConstraint("task_id", "attempt_no"),
        UniqueConstraint("task_id", "fence", name="uq_attempt_fence"),
        ForeignKeyConstraint(
            ("task_id", "dispatch_generation"),
            (
                "finintel.task_dispatch_generations.task_id",
                "finintel.task_dispatch_generations.dispatch_generation",
            ),
            name="fk_attempt_dispatch_generation",
        ),
        CheckConstraint("attempt_no > 0", name="ck_attempt_no_positive"),
        CheckConstraint("fence > 0", name="ck_attempt_fence_positive"),
        CheckConstraint(
            "state IN ('RUNNING','SUCCEEDED','FAILED','LOST','CANCELLED','ABORTED')",
            name="ck_attempt_state",
        ),
        CheckConstraint(
            "state <> 'RUNNING' OR (heartbeat_at IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_attempt_running_has_lease",
        ),
        CheckConstraint(
            "dispatch_generation >= 0",
            name="ck_attempt_dispatch_generation",
        ),
        Index(
            "uq_runtime_active_attempt",
            "task_id",
            unique=True,
            postgresql_where=text("state='RUNNING'"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    task_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.tasks.id"), nullable=False
    )
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    worker_id: Mapped[str | None] = mapped_column(Text)
    fence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime | None] = optional_datetime()
    heartbeat_at: Mapped[datetime | None] = optional_datetime()
    ended_at: Mapped[datetime | None] = optional_datetime()
    error: Mapped[JsonObject | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = created_at_column()
    lease_expires_at: Mapped[datetime | None] = optional_datetime()
    dispatch_generation: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )


class TaskDependency(Base):
    __tablename__ = "task_dependencies"
    __table_args__ = (
        CheckConstraint("task_id <> depends_on_id", name="ck_dependency_not_self"),
        CheckConstraint(
            "join_policy IN ('success','terminal_available','finally')",
            name="ck_dependency_join_policy",
        ),
        Index("ix_dependency_reverse", "depends_on_id"),
    )

    task_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.tasks.id"),
        primary_key=True,
    )
    depends_on_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.tasks.id"),
        primary_key=True,
    )
    join_policy: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'success'"))


class MediaHold(Base):
    __tablename__ = "media_holds"
    __table_args__ = (
        Index(
            "ix_media_holds",
            "artifact_id",
            postgresql_where=text("released_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    artifact_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.media_artifacts.id"), nullable=False
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType, ForeignKey("finintel.tasks.id"))
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    released_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


class AgentRun(Base):
    __tablename__ = "agent_runs"

    id: Mapped[uuid.UUID] = uuid_primary_key()
    task_attempt_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.task_attempts.id")
    )
    provider_config_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.provider_configs.id")
    )
    agent_kind: Mapped[str] = mapped_column(Text, nullable=False)
    model_snapshot: Mapped[JsonObject] = mapped_column(JSONB, nullable=False)
    compiled_prompt: Mapped[str | None] = mapped_column(Text)
    input_manifest: Mapped[JsonObject] = mapped_column(JSONB, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    finished_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


class AgentPromptVersion(Base):
    __tablename__ = "agent_prompt_versions"
    __table_args__ = (CheckConstraint("position >= 0", name="ck_agent_prompt_position"),)

    agent_run_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.agent_runs.id"),
        primary_key=True,
    )
    prompt_version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.prompt_versions.id"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True)


class ToolCall(Base):
    __tablename__ = "tool_calls"
    __table_args__ = (
        UniqueConstraint("agent_run_id", "call_no"),
        CheckConstraint("call_no > 0", name="ck_tool_call_no_positive"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    agent_run_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.agent_runs.id"), nullable=False
    )
    call_no: Mapped[int] = mapped_column(Integer, nullable=False)
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    tool_version: Mapped[str] = mapped_column(Text, nullable=False)
    arguments: Mapped[JsonObject] = mapped_column(JSONB, nullable=False)
    result: Mapped[JsonObject | None] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    finished_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


__all__ = [
    "AgentPromptVersion",
    "AgentRun",
    "MediaHold",
    "Task",
    "TaskAttempt",
    "TaskDependency",
    "TaskDispatchGeneration",
    "ToolCall",
]
