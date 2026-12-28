"""任务详情白名单投影。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from finintel.runtime.models import CostSource
from finintel.runtime.states import TaskState

type TraceSection = Literal["calls", "relations", "versions", "timeline", "slice"]
type TaskCallCategory = Literal["audio_transcription", "model", "other"]
type TaskRelationRole = Literal[
    "source_transcript",
    "correction",
    "source_corrections",
    "reading_layout",
    "timeline",
    "entity_recognition",
    "source_report",
    "report_index",
]
type PromptMessageKind = Literal[
    "instruction",
    "decision_protocol",
    "repair",
    "input",
    "tool_result",
    "previous_output",
]


class TaskSupplierAttempt(BaseModel):
    """合并结算内部保留的单次供应商请求证据，不返回原稿与音频质量明细。"""

    model_config = ConfigDict(extra="forbid")

    role: Literal["initial", "empty_recovery"]
    preprocessing: Literal["pcm16-v1", "gain-v1"]
    provider_request_id: str
    outcome: Literal["text", "empty"]
    duration_seconds: str
    amount: str
    currency: str
    input_tokens: int
    output_tokens: int
    audio_seconds: str
    pages: int


class TaskPromptMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant", "tool"]
    kind: PromptMessageKind
    content: str


class TaskPromptSnapshot(BaseModel):
    """本次调用实际发送的编译结果与修复上下文。"""

    model_config = ConfigDict(extra="forbid")

    messages: tuple[TaskPromptMessage, ...]
    messages_hash: str


class TaskCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cache_hit_input_tokens: int | None = None
    cache_miss_input_tokens: int | None = None
    request_profile: str | None = None
    thinking: bool | None = None

    id: UUID
    run_id: UUID
    attempt_no: int
    created_at: datetime
    provider: str
    category: TaskCallCategory = "other"
    model_id: str | None
    service: str
    tool: str | None
    state: Literal["submitted", "unknown", "settled"]
    amount: str | None
    currency: str
    cost_sources: list[CostSource] = Field(default_factory=list)
    estimated: bool
    input_tokens: int | None
    output_tokens: int | None
    audio_seconds: str | None
    pages: int | None
    model_version: str | None
    supplier_attempts: tuple[TaskSupplierAttempt, ...] = ()
    prompt_snapshot: TaskPromptSnapshot | None = None


class TaskRelation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    kind: str
    stage: str | None = None
    state: TaskState
    relation: Literal["upstream", "downstream", "related", "original", "rerun"]
    business_role: TaskRelationRole | None = None


class TaskPrompt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    template_id: UUID
    code: str
    revision: int


class TaskRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_profile: str | None = None
    thinking: bool | None = None
    policy_revision: int | None = None

    id: UUID
    attempt_no: int
    created_at: datetime
    scene: str
    provider: str | None
    model_id: str | None
    config_version: str | None
    runtime_revision: int | None
    simulated: bool | None
    model_versions: list[str]
    prompts: list[TaskPrompt]


class TaskTimelinePoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    point_id: str
    state: TaskState
    recorded_at: datetime | None
    attempt_no: int | None
    duration_ms: int | None


class TaskSliceScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_task_id: UUID
    live_session_id: UUID
    part_no: int = Field(ge=1)
    sequence: int = Field(ge=0)


class TaskSliceVersion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    revision: int = Field(ge=1)
    kind: Literal["raw_asr", "corrected"]
    role: Literal["output", "input", "citation"]


class TaskSliceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    kind: str
    stage: str
    state: TaskState
    match: Literal["segment", "window", "neighbor", "input", "citation"]
    versions: list[TaskSliceVersion]


class TaskTracePage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slice_scope: TaskSliceScope | None = Field(default=None, exclude_if=lambda v: v is None)
    items: list[TaskCall | TaskRelation | TaskRun | TaskTimelinePoint | TaskSliceItem]
    next_cursor: str | None
    total_count: int
