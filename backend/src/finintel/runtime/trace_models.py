"""任务详情白名单投影。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from finintel.runtime.states import TaskState

type TraceSection = Literal["calls", "relations", "versions", "timeline"]


class TaskCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    run_id: UUID
    attempt_no: int
    created_at: datetime
    provider: str
    model_id: str | None
    service: str
    tool: str | None
    state: Literal["submitted", "unknown", "settled"]
    amount: str | None
    currency: str
    estimated: bool
    input_tokens: int | None
    output_tokens: int | None
    audio_seconds: str | None
    pages: int | None
    model_version: str | None


class TaskRelation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    kind: str
    stage: str | None = None
    state: TaskState
    relation: Literal["upstream", "downstream", "original", "rerun"]


class TaskPrompt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    template_id: UUID
    code: str
    revision: int


class TaskRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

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


class TaskTracePage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[TaskCall | TaskRelation | TaskRun | TaskTimelinePoint]
    next_cursor: str | None
    total_count: int
