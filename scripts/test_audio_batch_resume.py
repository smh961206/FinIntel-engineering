"""M1-03 D09-03/04，候选实验的磁盘重读、补投和现行五片清单隔离。"""

import hashlib
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from evaluate_audio_batches import Batch, ClosedPiece, replay, resume_trial
from test_evaluate_audio_batches import stream

from finintel.db.models import RecordingRun
from finintel.recording import dispatch
from finintel.recording.lease import Ticket
from finintel.recording.rolling import RollingIndex
from test_r4_audio_tail import _spool

SESSION = UUID(int=1)
RUN = UUID(int=2)


def proof(raw: bytes) -> tuple[bytes, str]:
    return raw, hashlib.sha256(raw).hexdigest()


def digests(count: int) -> list[str]:
    return [proof(bytes([n]))[1] for n in range(count)]


@pytest.mark.parametrize("wait", [24_000, 25_000])
def test_restart_uses_previous_policy_and_handles_equal_deadline(tmp_path: Path, wait: int) -> None:
    pieces = stream(11)
    source = digests(11)
    checkpoint, frozen = resume_trial(
        pieces[:6],
        source[:6],
        session=SESSION,
        run=RUN,
        fence=1,
        until_ms=42_000,
        steady_wait_ms=wait,
    )
    path = tmp_path / "trial.json"
    path.write_bytes(checkpoint)
    # 只向新进程提供磁盘原件、独立摘要和完整输入。故意反转启动配置。
    process = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import json, sys
from dataclasses import asdict
from pathlib import Path
from uuid import UUID
from evaluate_audio_batches import ClosedPiece, resume_trial
raw, batches = resume_trial(
    [ClosedPiece(*row) for row in json.loads(sys.argv[3])], json.loads(sys.argv[4]),
    session=UUID(int=1), run=UUID(int=2), fence=1, until_ms=66_000, final=True,
    steady_wait_ms=int(sys.argv[5]), previous=(Path(sys.argv[1]).read_bytes(), sys.argv[2]),
)
print(json.dumps([raw.decode(), [asdict(b) for b in batches]]))
""",
            str(path),
            proof(checkpoint)[1],
            json.dumps([[p.start_ms, p.end_ms, p.closed_ms] for p in pieces]),
            json.dumps(source),
            str(49_000 - wait),
        ],
        cwd=Path(__file__).parent,
        text=True,
        capture_output=True,
        check=True,
        timeout=10,
    )
    result, additions = json.loads(process.stdout)
    expected = replay(pieces, until_ms=66_000, final=True, steady_wait_ms=wait)
    assert [*frozen, *(Batch(**item) for item in additions)] == expected
    assert [(b.first, b.stop) for b in expected] == (
        [(0, 2), (2, 6), (6, 10), (10, 11)] if wait == 24_000 else [(0, 2), (2, 7), (7, 11)]
    )
    assert path.read_bytes() == checkpoint
    # 已确认同一最终记录再交付，不能产生第二份新增批次。
    assert resume_trial(
        pieces,
        source,
        session=SESSION,
        run=RUN,
        fence=1,
        until_ms=66_000,
        final=True,
        previous=proof(result.encode()),
    ) == (result.encode(), ())


@pytest.mark.parametrize("cut", range(5))
def test_retry_and_gap_are_independent_of_restart_position(cut: int) -> None:
    pieces = [*stream(3), ClosedPiece(19_200, 19_840, 20_000)]
    source = digests(4)
    earlier, batches = resume_trial(
        pieces[:cut],
        source[:cut],
        session=SESSION,
        run=RUN,
        fence=1,
        until_ms=pieces[cut - 1].closed_ms if cut else 0,
    )

    def attempt() -> tuple[bytes, tuple[Batch, ...]]:
        return resume_trial(
            pieces,
            source,
            session=SESSION,
            run=RUN,
            fence=1,
            until_ms=20_001,
            final=True,
            previous=proof(earlier),
        )

    record, appended = attempt()
    assert attempt() == (record, appended)
    assert [*batches, *appended] == [
        Batch(0, 2, 12_000, "首批", None),
        Batch(2, 3, 20_000, "断点", 0),
        Batch(3, 4, 20_001, "尾批", None),
    ]


@pytest.mark.parametrize(
    "cause",
    [
        "session",
        "run",
        "fence",
        "digest",
        "clock",
        "media",
        "batch",
        "version",
        "truncated",
        "shorter",
        "earlier",
        "reopen",
        "final_append",
        "boolean",
    ],
)
def test_no_guessing_across_invalid_evidence(cause: str) -> None:
    pieces = stream(3)
    source = digests(3)
    ended = cause in ("reopen", "final_append")
    saved, _ = resume_trial(
        pieces[:2],
        source[:2],
        session=SESSION,
        run=RUN,
        fence=1,
        until_ms=13_000,
        final=ended,
    )
    prior = proof(saved)
    if cause == "truncated":
        prior = (saved[:-1], prior[1])
    if cause in ("batch", "version", "boolean"):
        data = json.loads(saved)
        if cause == "batch":
            data["batches"][0]["stop"] = 1
        elif cause == "version":
            data["schema"] = "audio-batch-trial.v2"
        else:
            data["fence"] = True
        prior = proof(json.dumps(data, sort_keys=True, separators=(",", ":")).encode())
    if cause == "digest":
        source[0] = source[1]
    elif cause == "clock":
        pieces[2] = replace(pieces[2], closed_ms=12_999)
    elif cause == "media":
        pieces[0] = replace(pieces[0], end_ms=5999)
    n = 1 if cause == "shorter" else 2 if cause == "reopen" else 3
    with pytest.raises(ValueError, match=r"实验|冻结|重分"):
        resume_trial(
            pieces[:n],
            source[:n],
            session=uuid4() if cause == "session" else SESSION,
            run=uuid4() if cause == "run" else RUN,
            fence=2 if cause == "fence" else 1,
            until_ms=12_999 if cause == "earlier" else 18_000,
            final=cause == "final_append",
            previous=prior,
        )


@pytest.mark.parametrize("gap", [0, 1_200])
def test_existing_rolling_index_never_enters_trial(tmp_path: Path, gap: int) -> None:
    ticket = Ticket(uuid4(), SESSION, RUN, 1, 1, trial=True)
    cursor = 0
    for i in range(10):
        if i == 3:
            cursor += gap
        _spool(tmp_path, i, cursor, cursor + 6_000)
        cursor += 6_000
    (tmp_path / "spool-000010.ts").touch()
    index = RollingIndex(tmp_path, ticket, 0)
    for count in (5, 10):
        info = index.checkpoint(publish_live=True)
        assert info
        run = RecordingRun(
            id=RUN, session_id=SESSION, fence=1, state="RECORDING", process_info=info
        )
        records = dispatch._manifest(tmp_path, run, real=True)
        assert len(records) == count
        groups = [(0, 3), (3, 5)] if gap else [(0, 5)]
        if count == 10:
            groups.append((5, 10))
        assert dispatch._batches(records) == groups
        path = tmp_path / info["manifest"]
        raw = path.read_bytes()
        with pytest.raises(ValueError, match="不重分"):
            resume_trial(
                [ClosedPiece(a, b, b) for a, b, _, _ in records],
                [item[3] for item in records],
                session=SESSION,
                run=RUN,
                fence=1,
                until_ms=cursor,
                previous=(raw, info["manifest_sha256"]),
            )
        assert path.read_bytes() == raw
        assert dispatch._manifest(tmp_path, run, real=True) == records
