"""Versioned runtime configuration loaded from the approved YAML files."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from finintel.runtime.errors import InvalidTaskInput
from finintel.runtime.states import JoinPolicy

NodeScope = Literal[
    "once",
    "serialized_session",
    "per_claim",
    "bounded_segment_join",
    "bounded_claim_join",
    "per_part",
    "per_segment",
    "per_selected_image",
    "per_image",
    "bounded_tool_loop",
    "compensation",
]
FailurePolicy = Literal["block", "partial", "retry_cleanup"]


class QueueDefinition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    concurrency: int = Field(ge=1)
    priority: int


class RuntimeLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    recordings: int = Field(ge=1)
    asr_per_session: int = Field(ge=1)
    timeline_per_session: int = Field(ge=1)
    heartbeat_seconds: float = Field(gt=0)
    lease_timeout_seconds: float = Field(gt=0)
    waiting_resume_seconds: float = Field(gt=0, le=3600)
    dispatch_reconcile_seconds: float = Field(gt=0)
    outbox_poll_seconds: float = Field(gt=0)
    retry_max_attempts: int = Field(ge=1)
    retry_delays_seconds: tuple[float, ...]
    retry_jitter_percent: int = Field(ge=0, le=100)
    provider_retry_after_honored: bool
    paid_provider_concurrency: str
    fairness: str

    @model_validator(mode="after")
    def validate_delays(self) -> RuntimeLimits:
        if len(self.retry_delays_seconds) + 1 < self.retry_max_attempts:
            raise ValueError("retry delays do not cover retry_max_attempts")
        return self


class QueueCatalog(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    version: str
    queues: dict[str, QueueDefinition]
    limits: RuntimeLimits


class DagNodeDefinition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    queue: str = Field(min_length=1)
    requires: tuple[str, ...] = ()
    join: JoinPolicy
    scope: NodeScope
    on_failure: FailurePolicy


class WorkflowDefinition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    trigger: str
    nodes: tuple[DagNodeDefinition, ...]

    @model_validator(mode="after")
    def validate_dag(self) -> WorkflowDefinition:
        node_ids = {node.id for node in self.nodes}
        if len(node_ids) != len(self.nodes):
            raise ValueError("workflow node ids must be unique")
        for node in self.nodes:
            unknown = set(node.requires) - node_ids
            if unknown:
                raise ValueError(f"node {node.id} has unknown dependencies: {sorted(unknown)}")
        done: set[str] = set()
        while len(done) < len(node_ids):
            ready = {
                node.id for node in self.nodes if node.id not in done and set(node.requires) <= done
            }
            if not ready:
                raise ValueError("workflow dependency graph contains a cycle")
            done.update(ready)
        return self


class DagCatalog(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    status: str
    join_policies: dict[str, str]
    dynamic_scope: str
    workflows: dict[str, WorkflowDefinition]

    @model_validator(mode="after")
    def validate_queues_and_policies(self) -> DagCatalog:
        expected = {policy.value for policy in JoinPolicy}
        if set(self.join_policies) != expected:
            raise ValueError(f"join policies must be exactly {sorted(expected)}")
        return self

    def workflow(self, key: str) -> WorkflowDefinition:
        try:
            return self.workflows[key]
        except KeyError as error:
            raise InvalidTaskInput(f"unknown workflow: {key}") from error


class RuntimeConfig(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    queues: QueueCatalog
    dags: DagCatalog

    def validate_queue_references(self) -> RuntimeConfig:
        missing = {
            node.queue
            for workflow in self.dags.workflows.values()
            for node in workflow.nodes
            if node.queue not in self.queues.queues
        }
        if missing:
            raise ValueError(f"DAG references unknown queues: {sorted(missing)}")
        return self


def _load_yaml(path: Path) -> dict[str, object]:
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a YAML object")
    return value


def discover_config_root(explicit: Path | None = None) -> Path:
    """Find config/ without embedding a workstation-specific absolute path."""
    if explicit is not None:
        root = explicit
    elif configured := os.environ.get("FININTEL_CONFIG_ROOT"):
        root = Path(configured)
    else:
        candidates: list[Path] = [
            Path.cwd(),
            *Path.cwd().parents,
            *Path(__file__).resolve().parents,
        ]
        matching = [path for path in candidates if (path / "config" / "workflows").is_dir()]
        if not matching:
            raise FileNotFoundError("FININTEL_CONFIG_ROOT or repository config/ is required")
        root = matching[0]
    if not (root / "config" / "workflows" / "dags.yaml").is_file():
        raise FileNotFoundError(f"missing DAG configuration below {root}")
    return root


def load_runtime_config(
    config_root: Path | None = None,
    *,
    queues_path: Path | None = None,
    dags_path: Path | None = None,
) -> RuntimeConfig:
    root = discover_config_root(config_root)
    queue_file = queues_path or root / "config" / "runtime" / "queues.yaml"
    dag_file = dags_path or root / "config" / "workflows" / "dags.yaml"
    config = RuntimeConfig(
        queues=QueueCatalog.model_validate(_load_yaml(queue_file)),
        dags=DagCatalog.model_validate(_load_yaml(dag_file)),
    )
    return config.validate_queue_references()


__all__ = [
    "DagCatalog",
    "DagNodeDefinition",
    "QueueCatalog",
    "QueueDefinition",
    "RuntimeConfig",
    "RuntimeLimits",
    "WorkflowDefinition",
    "discover_config_root",
    "load_runtime_config",
]
