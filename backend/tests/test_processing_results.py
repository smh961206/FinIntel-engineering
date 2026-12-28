"""ADR-320 只读统计口径和证据边界。"""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

from finintel.live_health import _summarize_stage_health
from finintel.processing_results import Piece, ProcessingSnapshot, position, summarize_pieces
from finintel.transcription.reading_layout import WINDOW_SIZE, ReadingBreaks, SourceLine


def test_attempts_waits_recovery_and_replacement_are_separate() -> None:
    states = [
        "PENDING",
        "QUEUED",
        "WAITING_AUTH",
        "WAITING_BUDGET",
        "WAITING_DEPENDENCY",
        "RETRY_WAITING",
        "RUNNING",
        "RECONCILING",
        "FAILED",
        "RECOVERED",
        "PARTIAL_SUCCESS",
        "SUCCESS",
        "CANCELLED",
        "CANCELLED",
    ]
    rows = [
        (
            "live_segment.asr",
            s,
            uuid4(),
            datetime.now(UTC),
            1,
            None,
            None,
            3 if s == "RUNNING" else 0,
        )
        for s in states
    ]
    (row,) = _summarize_stage_health(rows, {}, {rows[-1][2]})
    c = row.counts
    assert c
    assert row.pending == 6
    assert c.other == 0
    assert c.registering == c.queued == c.auth == c.budget == c.dependency == c.retrying == 1
    assert (
        c.completed
        == c.cancelled
        == c.replaced
        == c.checking
        == row.reconciling
        == row.running
        == 1
    )
    assert row.failures == 3
    assert row.unrecovered_failures == 2
    assert row.retries == 2
    assert c.executions == 3
    assert {i.state for i in row.issues} == {"FAILED", "PARTIAL_SUCCESS", "RECONCILING"}


def test_continuity_requires_first_gap_to_be_filled() -> None:
    assert position([(10, 30)], 30) == (0, 10)
    assert position([(20, 30), (0, 10)], 30) == (10, 20)
    assert position([(20, 30), (0, 10), (9, 20)], 30) == (30, None)
    assert position([], None) == (None, None)


def test_layout_boundaries_cross_windows_and_missing_proposals() -> None:
    lines = []
    layouts = {}
    for i in range(2):
        seq = WINDOW_SIZE - 1 + i
        line = SourceLine(
            id=uuid4(),
            part_no=1,
            sequence_no=seq,
            start_ms=i * 1000,
            end_ms=i * 1000 + 1000,
            precision="segment",
            raw_version_id=uuid4(),
            corrected_version_id=uuid4(),
            anchor_id=uuid4(),
            text="跨窗",
        )
        lines.append(
            Piece(
                uuid4(),
                line.start_ms,
                line.end_ms,
                line.id,
                1,
                seq,
                line.raw_version_id,
                line.anchor_id,
                True,
                line.corrected_version_id,
                None,
                0,
                True,
            )
        )
        ends = [2] if i else []
        layouts[line.id] = (
            line,
            ReadingBreaks(
                layout_version_id=uuid4(),
                sentence_ends=ends,
                paragraph_ends=ends,
                simulated=False,
                source="model",
            ),
        )
    view = ProcessingSnapshot(duration_ms=2000)
    summarize_pieces(view, lines, [], layouts, [])
    assert view.sentences == view.paragraphs == 1
    assert view.layout_windows == 2
    assert view.proposals is None
    assert view.accepted == 0
    assert view.unchanged == 2
    stale = ProcessingSnapshot(duration_ms=2000)
    summarize_pieces(stale, [replace(lines[0], corrected=uuid4()), lines[1]], [], layouts, [])
    assert stale.sentences is None
    assert stale.sentence_breaks == 1
    assert stale.layout_until_ms == 0
    assert stale.layout_pending == 1
    silent = replace(lines[0], text=False, corrected=None)
    empty = ProcessingSnapshot(duration_ms=2000)
    summarize_pieces(empty, [silent, lines[1]], [(0, 1000)], layouts, [])
    assert empty.recognized == 2
    assert empty.text_ms == 1000
    assert empty.layout_until_ms == 2000


def test_active_detail_only_aggregates_on_request() -> None:
    from unittest.mock import MagicMock

    from test_recording_read import DETECTED, api, row

    client, db = api()
    live = row(1)
    url = f"/live-sessions/{live['id']}"
    detail = MagicMock()
    detail.mappings.return_value = [live]
    jobs = [("live_segment.asr", "WAITING_BUDGET", uuid4(), DETECTED, 1, None, None, 0)]
    db.execute.side_effect = [detail, jobs]
    plain = client.get(url)
    assert plain.status_code == 200
    assert plain.json().get("processing") is None
    assert db.execute.await_count == 2
    head = MagicMock()
    head.one_or_none.return_value = None
    db.execute.side_effect = [detail, jobs, [], [], head, []]
    response = client.get(url, params={"include_processing": True})
    assert response.status_code == 200
    body = response.json()
    assert body["processing"]["asr_until_ms"] is None
    assert body["processing_media"]["audio_bps"] is None
    assert body["analysis_progress"] is None
    assert body["stage_health"][0]["counts"]["budget"] == 1
    denied, blocked = api(allowed=False)
    assert denied.get(url, params={"include_processing": True}).status_code == 401
    blocked.execute.assert_not_awaited()
