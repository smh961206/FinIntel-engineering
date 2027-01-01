"""合成场次走历史入口和真实时间轴发布逻辑。数据库与事件出口隔离。"""

import asyncio
import runpy
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    Document,
    DocumentVersion,
    LiveSession,
    TimelineEntry,
    VersionCitation,
    VersionInput,
)
from finintel.runtime.events import DomainEventWriter
from finintel.summary_phases import EXTRACTED_PREFIX, LIVE_EXCERPT_HEADING
from finintel.timeline import excerpt_repair, persistence
from finintel.timeline.delta import Evidence
from finintel.timeline.revision import Inputs
from finintel.timeline.transcript_final import ReplayReport
from test_coverage import line, measure


def test_preview_and_publish_short_quote(monkeypatch: pytest.MonkeyPatch) -> None:
    start, end = 1759680, 1765834
    lines = [line(i * 100000, i * 100000 + 6000) for i in range(32)]
    lines[16] = line(start, end, corrected=True).model_copy(update={"text": "嗯。"})
    lines.extend(line(i * 10000, i * 10000 + 5000) for i in range(320, 627))
    coverage = measure([(0, 6270000)], lines, [])
    session, content = coverage.session_id, coverage.content_id
    refs = [str(item.anchor_id) for item in lines[:32]]
    chapter = {
        "title": "市场回顾",
        "brief": "讨论市场",
        "brief_anchor_refs": refs,
        "limitations": [],
        "sections": [{"heading": "市场走势", "text": "回顾走势", "anchor_refs": refs}],
    }
    report = ReplayReport(
        input_hash="fixture",
        prompt_versions={},
        coverage=coverage,
        timeline=(),
        coverage_notes=(),
        report=chapter,
        limitations=(),
        chapters=(chapter,) * 3,
    )
    saved = DocumentVersion(
        id=uuid4(),
        body="原报告",
        input_hash=report.input_hash,
        payload={**report.model_dump(mode="json"), "simulated": False},
    )
    original = deepcopy(saved.payload)
    doc = Document(
        id=uuid4(), content_id=content, kind="timeline", state="active", current_version_id=uuid4()
    )
    rows = [
        TimelineEntry(
            entry_key=uuid4(),
            position=i,
            part_no=1,
            start_ms=x.start_ms,
            end_ms=x.end_ms,
            anchor_id=x.anchor_id,
            summary=x.text,
            heading=LIVE_EXCERPT_HEADING if i == 16 else "原题",
            state="closed",
        )
        for i, x in enumerate(lines[:32])
    ]
    target = lines[16]
    assert target.corrected_version_id
    head = DocumentVersion(
        id=doc.current_version_id,
        document_id=doc.id,
        revision=24,
        origin="system",
        schema_version="timeline-live-v1",
        payload={
            "simulated": False,
            "missing_ranges": [],
            "entry_anchors": {str(r.entry_key): [str(r.anchor_id)] for r in rows},
            "corrected_versions": {refs[16]: str(target.corrected_version_id)},
            "anchor_entity_hashes": dict.fromkeys(refs),
        },
    )
    db = Mock(spec=AsyncSession)
    live = SimpleNamespace(state="CLOSED", ended_at=coverage.ended_at, content_id=content)
    db.get.side_effect = lambda model, key, **kw: {
        (LiveSession, session): live,
        (DocumentVersion, head.id): head,
    }[model, key]
    db.scalar.return_value = 1
    stored = Mock()
    stored.one_or_none.return_value = doc

    def read(statement: Select[tuple[object, ...]]) -> object:
        return stored if statement.column_descriptions[0]["entity"] is Document else rows

    db.scalars.side_effect = read
    writes: list[object] = []
    db.add.side_effect = writes.append

    def snapshot(statement: Select[tuple[object, ...]]) -> list[tuple[object, ...]]:
        assert isinstance(statement, Select)
        entries = (
            rows
            if doc.current_version_id == head.id
            else [obj for obj in writes if isinstance(obj, TimelineEntry)]
        )
        return [
            tuple(getattr(row, str(col.key)) for col in statement.selected_columns)
            for row in entries
        ]

    db.execute.side_effect = snapshot

    repair = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/live77_short.py"))[
        "repair"
    ]
    current = AsyncMock(
        side_effect=lambda *a, **kw: next(
            (obj for obj in writes if isinstance(obj, DocumentVersion)), head
        )
    )
    for name, value in {
        "_REPAIR_SESSION": sha256(str(session).encode()).hexdigest(),
        "authorized_session": AsyncMock(return_value=session),
        "ready_coverage": AsyncMock(return_value=coverage),
        "current": AsyncMock(return_value=(None, saved)),
        "current_timeline": current,
    }.items():
        monkeypatch.setitem(repair.__globals__, name, value)
    monkeypatch.setattr(excerpt_repair, "current_timeline", current)
    inputs = Inputs(
        {target.anchor_id: target.corrected_version_id}, {}, (), None, {target.anchor_id: None}
    )
    for module in (excerpt_repair, persistence):
        monkeypatch.setattr(module, "read_inputs", AsyncMock(return_value=inputs))
    evidence = {
        x.anchor_id: Evidence(x.raw_version_id, 1, x.start_ms, x.end_ms) for x in lines[:32]
    }
    monkeypatch.setattr(persistence, "_evidence", AsyncMock(return_value=evidence))
    monkeypatch.setattr(persistence, "_lock_session", AsyncMock())
    monkeypatch.setattr(persistence, "audio_gaps", AsyncMock(return_value=[]))
    event = AsyncMock()
    monkeypatch.setattr(DomainEventWriter, "append", event)

    token = asyncio.run(repair(db, session))
    with pytest.raises(ValueError, match="单条摘录"):
        asyncio.run(repair(db, session, "wrong"))
    report_id = saved.id
    saved.id = uuid4()
    with pytest.raises(ValueError, match="单条摘录"):
        asyncio.run(repair(db, session, token))
    saved.id = report_id
    assert not writes
    event.assert_not_awaited()
    assert asyncio.run(repair(db, session, token)) == token
    with pytest.raises(ValueError, match="单条摘录"):
        asyncio.run(repair(db, session, token))
    assert saved.body == "原报告"
    assert saved.payload == original
    assert rows[16].heading == LIVE_EXCERPT_HEADING
    entries = [x for x in writes if isinstance(x, TimelineEntry)]
    assert entries[16].heading == EXTRACTED_PREFIX + "「嗯。」"
    assert [x.anchor_id for x in writes if isinstance(x, VersionCitation)] == [
        x.anchor_id for x in lines[:32]
    ]
    assert {x.input_version_id for x in writes if isinstance(x, VersionInput)} == {
        target.corrected_version_id,
        *(x.raw_version_id for x in lines[:32]),
    }
    assert [x for x in writes if isinstance(x, Document)] == [doc]
    assert [x.id for x in writes if isinstance(x, DocumentVersion)] == [doc.current_version_id]
    assert all(
        isinstance(x, (Document, DocumentVersion, TimelineEntry, VersionCitation, VersionInput))
        for x in writes
    )
    assert {call[0] for call in db.method_calls} <= {
        "get",
        "scalar",
        "scalars",
        "execute",
        "add",
        "flush",
    }
    assert all(isinstance(call.args[0], Select) for call in db.scalar.call_args_list)
    event.assert_awaited_once()
