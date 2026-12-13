"""Frozen task-config boundary without implementing the task runtime."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from finintel.config.models import EffectiveSettings


@dataclass(frozen=True, slots=True)
class TaskConfigSnapshot:
    version: str
    policy_hash: str
    payload: dict[str, Any]
    snapshot_hash: str


def build_task_config_snapshot(
    settings: EffectiveSettings,
    *,
    semantic_inputs: dict[str, Any],
    stage: str,
    config_signature: str,
) -> TaskConfigSnapshot:
    """Build a deterministic placeholder for later Task input_manifest use.

    This function freezes configuration only. It does not enqueue, execute or
    call an AI provider.
    """
    payload = {
        "version": "task-config-snapshot-v1",
        "config_policy_hash": settings.policy_hash,
        "stage": stage,
        "config_signature": config_signature,
        "semantic_inputs": semantic_inputs,
        "runtime_mode": settings.runtime.mode,
        "budget": settings.budget.model_dump(mode="json"),
        "schema_required": settings.runtime.schema_required,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return TaskConfigSnapshot(
        version="1.0",
        policy_hash=settings.policy_hash,
        payload=payload,
        snapshot_hash=hashlib.sha256(canonical.encode()).hexdigest(),
    )


__all__ = ["TaskConfigSnapshot", "build_task_config_snapshot"]
