"""录制异常诊断只保留固定字段，历史候选失败不冒充终止异常。"""

import asyncio
import errno
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from finintel.recording.lease import Ticket
from finintel.recording.quality import summarize
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor, TrialStream


def test_saved_stop_error_and_candidate_are_separate() -> None:
    now = datetime.now(UTC)
    historical = {"last_candidate_failure": "DOUYIN:FLV:IPC_TIMEOUT"}
    quality = summarize(now, [historical], [])
    assert quality
    assert quality.stop_error is None
    assert quality.last_candidate_failure == "FLV:IPC_TIMEOUT"

    current = {
        "stop_error_stage": "CAPTURE",
        "stop_error_type": "OSError",
        "stop_error_errno": errno.EIO,
        "last_candidate_failure": "DOUYIN:FLV:IPC_TIMEOUT",
    }
    quality = summarize(now, [historical, current], [])
    assert quality
    assert quality.stop_error
    assert quality.stop_error.stage == "CAPTURE"
    assert quality.stop_error.exception_type == "OSError"
    assert quality.stop_error.errno == errno.EIO
    assert quality.stop_error.errno_name == "EIO"
    assert quality.last_candidate_failure == "FLV:IPC_TIMEOUT"

    # 后续新运行不得继承历史终止异常或候选失败。
    quality = summarize(now, [current, {}], [])
    assert quality
    assert quality.stop_error is None
    assert quality.last_candidate_failure is None


def test_legacy_ffmpeg_error_and_invalid_diagnostic_fields() -> None:
    quality = summarize(
        datetime.now(UTC),
        [
            {
                "recoverable_failure": "RecorderProcessFailed",
                "ffmpeg_error_code": "TIMESTAMP",
                "ffmpeg_exit_code": 1,
                "last_candidate_failure": "DOUYIN:FLV:https://example.invalid/private",
            },
        ],
        [],
    )
    assert quality
    assert quality.stop_error
    assert quality.stop_error.ffmpeg_error_code == "TIMESTAMP"
    assert quality.stop_error.ffmpeg_exit_code == 1
    assert quality.last_candidate_failure is None
    invalid = summarize(
        datetime.now(UTC),
        [{"stop_error_type": "https://example.invalid/private", "ffmpeg_error_code": "secret"}],
        [],
    )
    assert invalid
    assert invalid.stop_error is None


def test_capture_records_stage_and_errno_without_exception_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Store:
        def __init__(self) -> None:
            self.terminal_info: dict[str, object] = {}

        async def acquire(
            self, creator_id: UUID, session_id: UUID, info: dict[str, object]
        ) -> Ticket:
            return Ticket(creator_id, session_id, uuid4(), 1, 1, True)

        async def update(
            self, ticket: Ticket, info: dict[str, object], *, terminal: str | None = None
        ) -> None:
            if terminal == "FAILED":
                self.terminal_info = info

    async def chunks() -> AsyncIterator[bytes]:
        yield b""

    async def prepare(ticket: Ticket) -> None:
        return None

    async def fail(*args: object, **kwargs: object) -> None:
        raise OSError(errno.EIO, "sensitive exception input")

    store = Store()
    monkeypatch.setattr(RecorderSupervisor, "_record", fail)
    with pytest.raises(OSError, match="sensitive exception input"):
        asyncio.run(
            RecorderSupervisor(tmp_path, store).capture(
                Session(uuid4(), datetime.now(UTC)),
                uuid4(),
                TrialStream(chunks()),
                start_ms=0,
                before_start=prepare,
            )
        )
    assert store.terminal_info == {
        "stop_reason": "FAILURE",
        "stop_error_stage": "CAPTURE",
        "stop_error_type": "OSError",
        "stop_error_errno": errno.EIO,
    }
