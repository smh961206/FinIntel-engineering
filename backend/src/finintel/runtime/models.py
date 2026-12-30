"""Versioned event payloads and API response DTOs."""

from __future__ import annotations

import uuid
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from finintel.runtime.states import TaskControl, TaskState


class EventTopic(StrEnum):
    LIVE_STARTED = "live.started"
    LIVE_ENDED = "live.ended"
    LIVE_RECORDING_UPDATED = "live.recording.updated"
    LIVE_RECORDING_INTERRUPTED = "live.recording.interrupted"
    TRANSCRIPT_SEGMENT_CREATED = "transcript.segment.created"
    TRANSCRIPT_SEGMENT_CORRECTED = "transcript.segment.corrected"
    TIMELINE_CREATED = "timeline.created"
    TIMELINE_UPDATED = "timeline.updated"
    TIMELINE_MERGED = "timeline.merged"
    INTELLIGENCE_CREATED = "intelligence.created"
    VERIFICATION_UPDATED = "verification.updated"
    DOCUMENT_UPDATED = "document.updated"
    REPORT_UPDATED = "report.updated"
    PREDICTION_UPDATED = "prediction.updated"
    CONTENT_UPDATED = "content.updated"
    CONTENT_MERGED = "content.merged"
    MEDIA_UPDATED = "media.updated"
    CREATOR_UPDATED = "creator.updated"
    AUTH_UPDATED = "auth.updated"
    NOTIFICATION_CREATED = "notification.created"
    NOTIFICATION_UPDATED = "notification.updated"
    BUDGET_THRESHOLD_REACHED = "budget.threshold_reached"
    INDEX_UPDATED = "index.updated"
    SYSTEM_UPDATED = "system.updated"
    TASK_STARTED = "task.started"
    TASK_PROGRESS = "task.progress"
    TASK_COMPLETED = "task.completed"
    TASK_FAILED = "task.failed"
    TASK_UPDATED = "task.updated"
    RESEARCH_TOOL_STARTED = "research.tool.started"
    RESEARCH_TOOL_COMPLETED = "research.tool.completed"
    RESEARCH_DELTA = "research.delta"
    RESEARCH_FINAL = "research.final"


class EventPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LivePayload(EventPayload):
    session_id: uuid.UUID
    recording_state: str
    session_state: str
    recorded_ms: int = Field(ge=0)


class TranscriptPayload(EventPayload):
    content_id: uuid.UUID
    version_id: uuid.UUID
    anchor_id: uuid.UUID
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)


class TimelinePayload(EventPayload):
    content_id: uuid.UUID
    document_id: uuid.UUID
    version_id: uuid.UUID
    base_version_id: uuid.UUID | None


class ResourcePayload(EventPayload):
    resource_id: uuid.UUID
    revision: int | None = Field(default=None, ge=0)
    version_id: uuid.UUID | None = None


class TaskPayload(EventPayload):
    task_id: uuid.UUID
    state: TaskState
    attempt_no: int = Field(ge=0)
    progress: float | None = Field(default=None, ge=0, le=1)
    reason: str | None


class ResearchToolPayload(EventPayload):
    research_id: uuid.UUID
    tool_call_id: uuid.UUID
    tool_name: str
    state: str


class ResearchDeltaPayload(EventPayload):
    research_id: uuid.UUID
    attempt_id: uuid.UUID
    sequence: int = Field(ge=0)
    text: str
    draft: Literal[True]


class ResearchFinalPayload(EventPayload):
    research_id: uuid.UUID
    version_id: uuid.UUID


PayloadModel = (
    LivePayload
    | TranscriptPayload
    | TimelinePayload
    | ResourcePayload
    | TaskPayload
    | ResearchToolPayload
    | ResearchDeltaPayload
    | ResearchFinalPayload
)

EVENT_PAYLOAD_TYPES: dict[EventTopic, type[EventPayload]] = {
    EventTopic.LIVE_STARTED: LivePayload,
    EventTopic.LIVE_ENDED: LivePayload,
    EventTopic.LIVE_RECORDING_UPDATED: LivePayload,
    EventTopic.LIVE_RECORDING_INTERRUPTED: LivePayload,
    EventTopic.TRANSCRIPT_SEGMENT_CREATED: TranscriptPayload,
    EventTopic.TRANSCRIPT_SEGMENT_CORRECTED: TranscriptPayload,
    EventTopic.TIMELINE_CREATED: TimelinePayload,
    EventTopic.TIMELINE_UPDATED: TimelinePayload,
    EventTopic.TIMELINE_MERGED: TimelinePayload,
    EventTopic.INTELLIGENCE_CREATED: ResourcePayload,
    EventTopic.VERIFICATION_UPDATED: ResourcePayload,
    EventTopic.DOCUMENT_UPDATED: ResourcePayload,
    EventTopic.REPORT_UPDATED: ResourcePayload,
    EventTopic.PREDICTION_UPDATED: ResourcePayload,
    EventTopic.CONTENT_UPDATED: ResourcePayload,
    EventTopic.CONTENT_MERGED: ResourcePayload,
    EventTopic.MEDIA_UPDATED: ResourcePayload,
    EventTopic.CREATOR_UPDATED: ResourcePayload,
    EventTopic.AUTH_UPDATED: ResourcePayload,
    EventTopic.NOTIFICATION_CREATED: ResourcePayload,
    EventTopic.NOTIFICATION_UPDATED: ResourcePayload,
    EventTopic.BUDGET_THRESHOLD_REACHED: ResourcePayload,
    EventTopic.INDEX_UPDATED: ResourcePayload,
    EventTopic.SYSTEM_UPDATED: ResourcePayload,
    EventTopic.TASK_STARTED: TaskPayload,
    EventTopic.TASK_PROGRESS: TaskPayload,
    EventTopic.TASK_COMPLETED: TaskPayload,
    EventTopic.TASK_FAILED: TaskPayload,
    EventTopic.TASK_UPDATED: TaskPayload,
    EventTopic.RESEARCH_TOOL_STARTED: ResearchToolPayload,
    EventTopic.RESEARCH_TOOL_COMPLETED: ResearchToolPayload,
    EventTopic.RESEARCH_DELTA: ResearchDeltaPayload,
    EventTopic.RESEARCH_FINAL: ResearchFinalPayload,
}


def validate_payload(topic: EventTopic, payload: dict[str, object]) -> EventPayload:
    payload_type = EVENT_PAYLOAD_TYPES[topic]
    return payload_type.model_validate(payload)


class EventEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1"] = "1"
    epoch: uuid.UUID
    event_id: Annotated[str, Field(pattern=r"^[0-9]+$")]
    occurred_at: AwareDatetime
    object_id: uuid.UUID | None
    topic: EventTopic
    payload: PayloadModel

    @model_validator(mode="after")
    def validate_payload_kind(self) -> EventEnvelope:
        expected = EVENT_PAYLOAD_TYPES[self.topic]
        if not isinstance(self.payload, expected):
            raise ValueError(f"payload does not match topic {self.topic}")
        return self


class ResetReason(StrEnum):
    CURSOR_EXPIRED = "cursor_expired"
    EPOCH_CHANGED = "epoch_changed"
    CURSOR_AHEAD = "cursor_ahead"
    SCHEMA_UNSUPPORTED = "schema_unsupported"


class StreamResetPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: ResetReason
    snapshot_url: Literal["/api/v1/snapshot"] = "/api/v1/snapshot"


class TaskCorrectionVersions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: uuid.UUID | None
    source_revision: int | None = Field(ge=1)
    result_revision: int = Field(ge=1)
    result_status: Literal["current", "newer", "human", "unknown"]


class TaskCorrectionEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original: str
    replacement: str
    reason: str
    start: int | None = Field(default=None, ge=0, exclude_if=lambda v: v is None)
    end: int | None = Field(default=None, ge=1, exclude_if=lambda v: v is None)


class TaskResultSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    heading: str
    text: str


class TaskResultDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_id: uuid.UUID | None
    text: str
    source_text: str | None
    edits: list[TaskCorrectionEdit] | None
    correction_versions: TaskCorrectionVersions | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    title: str | None = None
    brief: str | None = None
    sections: list[TaskResultSection] | None = None


type CostKind = Literal["manual_upper_bound", "estimated", "reported", "reconciled"]


class CostSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: CostKind
    amount: str = Field(pattern=r"^-?[0-9]+(\.[0-9]{1,8})?$")


class TaskBill(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tokens: int | None = None
    audio_seconds: Decimal | None = None
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    amount: str | None = Field(pattern=r"^-?[0-9]+(\.[0-9]{1,8})?$")
    cost_sources: list[CostSource] = Field(default_factory=list)
    estimated: bool
    pending: bool
    unknown: bool


class TaskReviewSide(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid: bool
    output: dict[str, Any] | None = None
    reason: str | None = None
    elapsed_ms: int = Field(ge=0)
    model: str
    agent_run_id: uuid.UUID | None = None
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cost_cny: str | None = None
    cost_unknown: bool = False


class TaskReviewDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["replay", "provider"]
    task_code: str
    sample_version_ids: tuple[uuid.UUID, ...]
    baseline: TaskReviewSide
    candidate: TaskReviewSide
    safe_to_review: bool


CorrectionSource = Literal["model", "legacy", "simulated", "unknown"]


class TaskExceptionReview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    archived: bool
    mode: Literal["archive", "manual_closure"] = "archive"


type ExceptionStatus = Literal[
    "SOURCE_LOST", "REVIEW_REQUIRED", "REPROCESS", "DELIVERED_PENDING", "RECOVERED"
]


class TaskFailureGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: Literal["FAILED", "LOST"]
    label: str | None = Field(default=None, exclude_if=lambda v: v is None)
    code: str | None = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,79}$")
    count: int = Field(ge=1)
    first_attempt: int = Field(ge=1)
    last_attempt: int = Field(ge=1)
    first_at: AwareDatetime | None
    last_at: AwareDatetime | None


class TaskIssueHistory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    failure_count: int = Field(ge=1)
    retry_succeeded: bool
    groups: list[TaskFailureGroup] | None = Field(default=None, exclude_if=lambda v: v is None)


class TaskContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reconciliation_kind: Literal["BILLING", "DELIVERED", "DELIVERY", "OTHER", "CLOSED"] | None = (
        None
    )
    exception_status: ExceptionStatus | None = None
    closure_tag: str | None = None
    review_tag: str | None = None
    archived: bool = False
    issue_history: TaskIssueHistory | None = Field(default=None, exclude_if=lambda v: v is None)
    recovery_task_id: uuid.UUID | None = Field(default=None, exclude_if=lambda v: v is None)
    replacement_task_id: uuid.UUID | None = None
    historical_state: Literal["RECOVERED", "RECONCILING"] | None = None
    bills: list[TaskBill] = Field(default_factory=list)
    content_title: str | None = None
    creator_name: str | None = None
    platform: Literal["bilibili", "douyin"] | None = None
    live_session_id: uuid.UUID | None = None
    scope: str | None = None
    sequence: int | None = Field(default=None, ge=0)
    playback_start_ms: int | None = Field(default=None, ge=0)
    result_summary: str | None = None
    correction_source: CorrectionSource | None = None
    result_preview: str | None = None
    result_detail: TaskResultDetail | None = None
    review_detail: TaskReviewDetail | None = None
    simulated: bool | None = None


class TaskDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    kind: str
    stage: str | None = None
    content_id: uuid.UUID | None
    context: TaskContext | None = None
    state: TaskState
    control: TaskControl
    reason: str | None
    progress: float | None = Field(default=None, ge=0, le=1)
    attempt_no: int = Field(ge=0)
    duration_ms: int | None = Field(default=None, ge=0, exclude_if=lambda value: value is None)
    available_at: AwareDatetime
    updated_at: AwareDatetime
    revision: int = Field(ge=0)
    result_version_ids: list[uuid.UUID]
    result_resource_url: str | None
    missing_inputs: list[str]
    cancel_allowed: bool


class AttemptDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    attempt_no: int = Field(ge=0)
    state: str
    started_at: AwareDatetime | None
    ended_at: AwareDatetime | None
    duration_ms: int | None = Field(default=None, ge=0)
    error_code: str | None


class CoverageGapDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str
    start_ms: int = Field(ge=0)
    end_ms: int | None = Field(default=None, ge=0)


class TaskOutcomeDTO(BaseModel):
    """区分任务是否执行成功与发布内容是否完整覆盖源材料。"""

    model_config = ConfigDict(extra="forbid")

    execution_state: Literal["SUCCEEDED"] = "SUCCEEDED"
    coverage_state: Literal["COMPLETE", "PARTIAL"]
    coverage_gaps: list[CoverageGapDTO] = Field(default_factory=list)


class TaskSummary(BaseModel):
    """筛选范围内各项可交叉，每个业务任务在同一项只计一次。"""

    model_config = ConfigDict(extra="forbid")

    active: int = Field(ge=0)
    waiting: int = Field(ge=0)
    attention: int = Field(ge=0)
    partial: int = Field(ge=0)
    archived: int = Field(default=0, ge=0)
    recovered: int = Field(default=0, ge=0)
    replaced: int = Field(default=0, ge=0)
    cancelled: int = Field(default=0, ge=0)
    unresolved: int = Field(default=0, ge=0)
    reconciling: int = Field(default=0, ge=0)
    billing_pending: int = Field(default=0, ge=0)
    delivered_pending: int = Field(default=0, ge=0)
    manually_closed: int = Field(default=0, ge=0)
    delivery_pending: int = Field(default=0, ge=0)
    other_pending: int = Field(default=0, ge=0)
    completed_today: int = Field(ge=0)


type PromptUsage = Literal["production", "review"]
type TaskSort = Literal["created", "updated", "state", "duration", "cost"]


class TaskPage(BaseModel):
    prompt_usage: PromptUsage | None = Field(default=None, exclude_if=lambda value: value is None)
    prompt_version_id: uuid.UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    sort: TaskSort | None = Field(default=None, exclude_if=lambda value: value is None)
    total_count: int = Field(ge=0)
    summary: TaskSummary | None = Field(default=None, exclude_if=lambda value: value is None)
    model_config = ConfigDict(extra="forbid")

    items: list[TaskDTO]
    next_cursor: str | None


class AttemptPage(BaseModel):
    total_count: int = Field(ge=0)
    model_config = ConfigDict(extra="forbid")

    items: list[AttemptDTO]
    next_cursor: str | None


class Accepted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: uuid.UUID
    state: TaskState
    status_url: str
    resource_id: uuid.UUID | None
    resource_url: str | None


class RerunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: str = Field(min_length=1)
    use_latest_config: bool = True
    reason: str = Field(min_length=1)


class Ack(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: Literal[True] = True


class BudgetDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currency: str
    daily_limit: str
    monthly_limit: str
    day_available: str = "0.00"
    month_available: str = "0.00"
    day_spent: str
    month_spent: str
    day_tokens: int | None = None
    month_tokens: int | None = None
    day_audio_seconds: Decimal | None = None
    month_audio_seconds: Decimal | None = None
    day_reserved: str
    month_reserved: str
    revision: int = Field(ge=0)


class StorageDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_bytes: int = Field(ge=0)
    free_bytes: int = Field(ge=0)
    media_bytes: int = Field(ge=0)
    protected_bytes: int = Field(ge=0)
    state: str


class SnapshotDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    epoch: uuid.UUID
    cursor: str = Field(pattern=r"^[0-9]+$")
    creators: list[dict[str, object]]
    live_sessions: list[dict[str, object]]
    active_tasks: list[TaskDTO]
    budget: BudgetDTO
    storage: StorageDTO
    unread_notifications: int = Field(ge=0)


class Problem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str
    title: str
    status: int = Field(ge=0)
    detail: str | None = None
    code: str
    request_id: str
    retryable: bool = True
    field_errors: list[dict[str, str]] | None = None


class EventReadState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    epoch: uuid.UUID
    high_watermark: int = Field(ge=0)
    earliest_event_id: int | None = Field(default=None, ge=1)
    events: list[EventEnvelope]


__all__ = [
    "EVENT_PAYLOAD_TYPES",
    "Accepted",
    "Ack",
    "AttemptDTO",
    "AttemptPage",
    "BudgetDTO",
    "EventEnvelope",
    "EventPayload",
    "EventReadState",
    "EventTopic",
    "LivePayload",
    "Problem",
    "RerunRequest",
    "ResearchDeltaPayload",
    "ResearchFinalPayload",
    "ResearchToolPayload",
    "ResetReason",
    "ResourcePayload",
    "SnapshotDTO",
    "StorageDTO",
    "StreamResetPayload",
    "TaskDTO",
    "TaskPage",
    "TaskPayload",
    "TimelinePayload",
    "TranscriptPayload",
    "validate_payload",
]
