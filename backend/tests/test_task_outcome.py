import asyncio
from types import SimpleNamespace
from uuid import uuid4

from finintel.runtime.api import _task_outcome


class _Session:
    def __init__(self, version: object) -> None:
        self.version = version

    async def __aenter__(self) -> "_Session":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def get(self, model: object, key: object) -> object:
        return self.version


class _Database:
    def __init__(self, version: object) -> None:
        self.version = version

    def session(self) -> _Session:
        return _Session(self.version)


def _runtime(version: object) -> SimpleNamespace:
    return SimpleNamespace(database=_Database(version))


def test_partial_coverage_is_reported_separately_from_execution_success() -> None:
    version_id = uuid4()
    task = SimpleNamespace(
        state="PARTIAL_SUCCESS",
        result_manifest={"result_version_ids": [str(version_id)]},
    )
    runtime = _runtime(
        SimpleNamespace(
            payload={
                "coverage": {
                    "partial": True,
                    "gaps": [
                        {
                            "reason": "MEDIA_DISCONTINUITY",
                            "start_ms": 129112,
                            "end_ms": 135559,
                            "precision": "SEGMENT",
                        },
                        {"reason": "AUDIO_MISSING", "start_ms": 199626, "end_ms": 199642},
                    ],
                }
            }
        )
    )

    outcome = asyncio.run(_task_outcome(runtime, task))  # type: ignore[arg-type]

    assert outcome is not None
    assert outcome.execution_state == "SUCCEEDED"
    assert outcome.coverage_state == "PARTIAL"
    assert [gap.reason for gap in outcome.coverage_gaps] == [
        "MEDIA_DISCONTINUITY",
        "AUDIO_MISSING",
    ]


def test_partial_success_without_published_coverage_keeps_legacy_semantics() -> None:
    task = SimpleNamespace(state="PARTIAL_SUCCESS", result_manifest={"result_version_ids": []})

    assert asyncio.run(_task_outcome(_runtime(None), task)) is None  # type: ignore[arg-type]
