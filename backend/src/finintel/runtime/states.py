"""Approved Task and Attempt state machines.

The values intentionally mirror config/runtime/task-states.yaml and the
existing PostgreSQL checks.  Tests keep configuration and code synchronized.
"""

from __future__ import annotations

from enum import StrEnum
from types import MappingProxyType
from typing import Final

from finintel.runtime.errors import InvalidAttemptTransition, InvalidTaskTransition


class TaskState(StrEnum):
    PENDING = "PENDING"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING_DEPENDENCY = "WAITING_DEPENDENCY"
    WAITING_BUDGET = "WAITING_BUDGET"
    WAITING_AUTH = "WAITING_AUTH"
    RETRY_WAITING = "RETRY_WAITING"
    PARTIAL_SUCCESS = "PARTIAL_SUCCESS"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    SUCCESS = "SUCCESS"


class TaskControl(StrEnum):
    NONE = "none"
    PAUSE_REQUESTED = "pause_requested"
    PAUSED = "paused"
    CANCEL_REQUESTED = "cancel_requested"


class AttemptState(StrEnum):
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    LOST = "LOST"
    CANCELLED = "CANCELLED"
    ABORTED = "ABORTED"


class JoinPolicy(StrEnum):
    SUCCESS = "success"
    TERMINAL_AVAILABLE = "terminal_available"
    FINALLY = "finally"


TASK_TRANSITIONS: Final[MappingProxyType[TaskState, frozenset[TaskState]]] = MappingProxyType(
    {
        TaskState.PENDING: frozenset(
            {
                TaskState.WAITING_DEPENDENCY,
                TaskState.QUEUED,
                TaskState.FAILED,
                TaskState.CANCELLED,
            }
        ),
        TaskState.WAITING_DEPENDENCY: frozenset(
            {TaskState.QUEUED, TaskState.FAILED, TaskState.CANCELLED}
        ),
        TaskState.WAITING_BUDGET: frozenset(
            {TaskState.QUEUED, TaskState.FAILED, TaskState.CANCELLED}
        ),
        TaskState.WAITING_AUTH: frozenset(
            {TaskState.QUEUED, TaskState.FAILED, TaskState.CANCELLED}
        ),
        TaskState.RETRY_WAITING: frozenset(
            {TaskState.QUEUED, TaskState.FAILED, TaskState.CANCELLED}
        ),
        TaskState.QUEUED: frozenset(
            {
                TaskState.RUNNING,
                TaskState.WAITING_DEPENDENCY,
                TaskState.WAITING_BUDGET,
                TaskState.WAITING_AUTH,
                TaskState.CANCELLED,
                TaskState.FAILED,
            }
        ),
        TaskState.RUNNING: frozenset(
            {
                TaskState.SUCCESS,
                TaskState.PARTIAL_SUCCESS,
                TaskState.FAILED,
                TaskState.CANCELLED,
                TaskState.WAITING_DEPENDENCY,
                TaskState.WAITING_BUDGET,
                TaskState.WAITING_AUTH,
                TaskState.RETRY_WAITING,
            }
        ),
        TaskState.SUCCESS: frozenset(),
        TaskState.PARTIAL_SUCCESS: frozenset(),
        TaskState.FAILED: frozenset(),
        TaskState.CANCELLED: frozenset(),
    }
)

TASK_STATES: Final[frozenset[TaskState]] = frozenset(TaskState)
TASK_TERMINAL_STATES: Final[frozenset[TaskState]] = frozenset(
    {
        TaskState.SUCCESS,
        TaskState.PARTIAL_SUCCESS,
        TaskState.FAILED,
        TaskState.CANCELLED,
    }
)

ATTEMPT_TRANSITIONS: Final[MappingProxyType[AttemptState, frozenset[AttemptState]]] = (
    MappingProxyType(
        {
            AttemptState.RUNNING: frozenset(
                {
                    AttemptState.SUCCEEDED,
                    AttemptState.FAILED,
                    AttemptState.LOST,
                    AttemptState.CANCELLED,
                    AttemptState.ABORTED,
                }
            ),
            AttemptState.SUCCEEDED: frozenset(),
            AttemptState.FAILED: frozenset(),
            AttemptState.LOST: frozenset(),
            AttemptState.CANCELLED: frozenset(),
            AttemptState.ABORTED: frozenset(),
        }
    )
)
ATTEMPT_TERMINAL_STATES: Final[frozenset[AttemptState]] = frozenset(
    {
        AttemptState.SUCCEEDED,
        AttemptState.FAILED,
        AttemptState.LOST,
        AttemptState.CANCELLED,
        AttemptState.ABORTED,
    }
)


def ensure_task_transition(current: str | TaskState, target: str | TaskState) -> TaskState:
    source_state = TaskState(current)
    target_state = TaskState(target)
    if target_state not in TASK_TRANSITIONS[source_state]:
        raise InvalidTaskTransition(f"task cannot transition from {source_state} to {target_state}")
    return target_state


def ensure_attempt_transition(
    current: str | AttemptState,
    target: str | AttemptState,
) -> AttemptState:
    source_state = AttemptState(current)
    target_state = AttemptState(target)
    if target_state not in ATTEMPT_TRANSITIONS[source_state]:
        raise InvalidAttemptTransition(
            f"attempt cannot transition from {source_state} to {target_state}"
        )
    return target_state


def is_terminal_task_state(state: str | TaskState) -> bool:
    return TaskState(state) in TASK_TERMINAL_STATES


__all__ = [
    "ATTEMPT_TERMINAL_STATES",
    "ATTEMPT_TRANSITIONS",
    "TASK_STATES",
    "TASK_TERMINAL_STATES",
    "TASK_TRANSITIONS",
    "AttemptState",
    "JoinPolicy",
    "TaskControl",
    "TaskState",
    "ensure_attempt_transition",
    "ensure_task_transition",
    "is_terminal_task_state",
]
