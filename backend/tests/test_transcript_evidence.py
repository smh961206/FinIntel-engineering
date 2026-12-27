"""逐字稿双稿的授权、查询投影与校时来源，离线使用测试会话和临时缓存。"""

import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncSession

from finintel import live_documents
from finintel.db.session import Database
from finintel.live_documents import Line
from finintel.live_read import build_live_router
from finintel.transcription import alignment
from finintel.transcription.correction_evidence import project_evidence
from finintel.transcription.reading_layout import ReadingBreaks, SourceLine
from finintel.transcription.reading_query import line_query

CONTENT = uuid4()
URL = f"/contents/{CONTENT}/transcript"
PG: type[Dialect] = postgresql.dialect
VERSION = uuid4()
LINE = SourceLine(
    id=uuid4(),
    part_no=1,
    sequence_no=0,
    start_ms=10,
    end_ms=1000,
    precision="segment",
    raw_version_id=uuid4(),
    corrected_version_id=VERSION,
    anchor_id=uuid4(),
    text="成交额",
)
RAW = "成郊"
EDIT = dict(start=0, end=2, original=RAW, replacement=LINE.text, reason="核准词对", kind="term")
CANDIDATE = dict(text="三元", reason="未满足自动采纳条件", candidates=["三亿"])
SEGMENT = dict(
    segment_ref=str(LINE.id),
    corrected_text=LINE.text,
    edits=[EDIT],
    uncertain_terms=[CANDIDATE],
)


def api(*, allowed: bool = True) -> tuple[TestClient, MagicMock]:
    database = MagicMock(spec=Database)
    db = MagicMock(spec=AsyncSession)
    database.session.return_value.__aenter__.return_value = db

    async def require_session() -> None:
        if not allowed:
            raise HTTPException(401, "未登录")

    app = FastAPI()
    app.include_router(build_live_router(database, require_session))
    return TestClient(app), db


def test_dual_text_requires_session_and_original_anchor() -> None:
    client, db = api(allowed=False)
    assert client.get(URL, params={"include_raw": True}).status_code == 401
    db.scalar.assert_not_awaited()
    db.execute.assert_not_awaited()
    client, db = api()
    rows = MagicMock()
    rows.mappings.return_value.all.return_value = [
        dict(LINE.model_dump(), anchor_id=None, raw_text=RAW)
    ]
    db.execute.return_value = rows
    assert client.get(URL).status_code == 503


def test_only_display_query_selects_original_from_same_documents() -> None:
    shared = line_query(CONTENT)
    display = line_query(CONTENT, include_raw=True)
    assert set(shared.selected_columns.keys()) == set(SourceLine.model_fields)
    assert list(display.selected_columns.keys()) == [*shared.selected_columns.keys(), "raw_text"]
    sql = str(display.compile(dialect=PG(), compile_kwargs={"literal_binds": True}))
    assert sql.count(f"content_id = '{CONTENT}'") == 3
    assert "documents.kind = 'raw_asr'" in sql
    assert "documents_1.kind = 'transcript'" in sql
    assert "document_versions.document_id = finintel.documents.id" in sql
    assert "document_versions_1.document_id = documents_1.id" in sql
    assert "THEN finintel.document_versions.body END AS raw_text" in sql
    assert "source_anchors.source_version_id = finintel.document_versions.id" in sql


def cache(path: Path, corrected: UUID | None, text: str, word: list[int]) -> None:
    identity = [
        str(CONTENT),
        str(LINE.id),
        str(LINE.raw_version_id),
        str(corrected) if corrected else None,
        LINE.start_ms,
        LINE.end_ms,
        text,
    ]
    key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
    data = {"revision": alignment.REVISION, "key": key, "words": [word]}
    (path / f"{key}.json").write_text(json.dumps(data))


@pytest.mark.parametrize("original", [RAW, "旧原稿", None])
def test_independent_alignment_and_unchanged_reading_page(
    original: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(alignment, "CACHE", tmp_path)
    cache(tmp_path, LINE.corrected_version_id, LINE.text, [1, 3, 400, 880])
    cache(tmp_path, None, RAW, [0, 2, 90, 390])
    breaks = ReadingBreaks(
        layout_version_id=uuid4(), sentence_ends=[3], paragraph_ends=[3], simulated=False
    )
    monkeypatch.setattr(live_documents, "audio_boundaries", AsyncMock(return_value=frozenset()))
    monkeypatch.setattr(
        live_documents, "current_layouts", AsyncMock(return_value={LINE.id: (LINE, breaks)})
    )
    client, db = api()
    rows = MagicMock()
    rows.mappings.return_value.all.return_value = [
        dict(LINE.model_dump(), raw_text=original),
        dict(
            LINE.model_dump(), id=uuid4(), sequence_no=1, corrected_version_id=uuid4(), raw_text=RAW
        ),
    ]
    proof = [(VERSION, LINE.raw_version_id, LINE.anchor_id, "model", SEGMENT)]
    db.execute.side_effect = [rows, [(LINE.id, [80])], proof]
    response = client.get(URL, params={"limit": 1, "include_raw": True})
    assert response.status_code == 200
    assert "raw_text" in db.execute.await_args_list[0].args[0].selected_columns
    page = response.json()
    assert page["next_cursor"] == str(LINE.id)
    (item,) = page["items"]
    assert item["text"] == LINE.text
    assert item["reading_breaks"] == breaks.model_dump(mode="json")
    assert item["word_times"] == [{"offset": 1, "until": 3, "start_ms": 400, "end_ms": 880}]
    assert item.get("raw_text") == original
    assert db.execute.await_count == (3 if original else 2)
    if original == RAW:
        assert item["correction_evidence"] == {
            "source": "model",
            "edits": [dict(EDIT, attention=False)],
            "uncertain_terms": [dict(CANDIDATE, attention=True)],
        }
        compiled = db.execute.await_args_list[2].args[0].compile(dialect=PG())
        sql = str(compiled)
        assert [VERSION] in compiled.params.values()
        assert list(compiled.params.values()).count(CONTENT) == 3
        assert "PT-025" in compiled.params.values()
        assert "VALIDATED" in compiled.params.values()
        assert "segment" in compiled.params.values()
        assert "proposals" not in compiled.params.values()
        assert "version_inputs.role =" in sql
        assert "version_citations.position =" in sql
        assert "source_anchors.source_version_id = document_versions_1.id" in sql
        assert "source_anchors.quote_text = document_versions_1.body" in sql
        assert "documents.current_version_id = finintel.document_versions.id" in sql
        assert "documents_1.current_version_id = document_versions_1.id" in sql
        assert item["raw_word_times"] == [{"offset": 0, "until": 2, "start_ms": 90, "end_ms": 390}]
    else:
        assert "correction_evidence" not in item
        assert "raw_word_times" not in item


@pytest.mark.parametrize("corrected", [True, False])
def test_legacy_pauses_only_apply_to_displayed_text(
    corrected: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(alignment, "CACHE", tmp_path)
    monkeypatch.setattr(live_documents, "audio_boundaries", AsyncMock(return_value=None))
    monkeypatch.setattr(live_documents, "current_layouts", AsyncMock(return_value={}))
    client, db = api()
    rows = MagicMock()
    row = dict(LINE.model_dump(), raw_text=RAW)
    if not corrected:
        row.update(text=RAW, corrected_version_id=None, raw_text=None)
    rows.mappings.return_value.all.return_value = [row]
    db.execute.side_effect = [rows, [(LINE.id, [80])], []]
    item = client.get(URL, params={"include_raw": True}).json()["items"][0]
    assert item["word_times"] == [{"offset": 0, "until": 1, "start_ms": 90, "end_ms": 1000}]
    assert "raw_word_times" not in item
    assert db.execute.await_count == (3 if corrected else 2)
    assert "correction_evidence" not in item
    if corrected:
        assert item["raw_text"] == RAW
        assert item["text"] == LINE.text
    else:
        assert "raw_text" not in item
        assert item["text"] == RAW


@pytest.mark.parametrize("params", [{}, {"include_raw": False}])
def test_default_page_preserves_strict_single_text_response(
    params: dict[str, bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live_documents, "audio_boundaries", AsyncMock(return_value=None))
    monkeypatch.setattr(live_documents, "current_layouts", AsyncMock(return_value={}))
    monkeypatch.setattr(live_documents, "read_alignment", lambda *args: [])
    client, db = api()
    rows = MagicMock()
    rows.mappings.return_value.all.return_value = [LINE.model_dump()]
    db.execute.side_effect = [rows, []]
    response = client.get(URL, params=params)
    assert response.status_code == 200
    assert db.execute.await_count == 2
    assert "raw_text" not in db.execute.await_args_list[0].args[0].selected_columns
    (item,) = response.json()["items"]
    assert item["text"] == LINE.text
    assert "raw_text" not in item
    assert "raw_word_times" not in item
    assert "correction_evidence" not in item


@pytest.mark.parametrize("source", ["model", "legacy", "simulated"])
def test_verified_zero_edits_has_a_distinct_response(source: str) -> None:
    line = Line(**LINE.model_dump(), raw_text=LINE.text)
    segment = dict(SEGMENT, edits=[], uncertain_terms=[])
    result = project_evidence(line, VERSION, LINE.raw_version_id, LINE.anchor_id, source, segment)
    assert result is not None
    assert result.model_dump() == {"source": source, "edits": [], "uncertain_terms": []}


def test_edits_replay_in_code_points_and_protected_changes_get_a_read_only_hint() -> None:
    line = Line(**dict(LINE.model_dump(), text="😀昨日下跌"), raw_text="😀今天上涨")
    edits = [
        dict(EDIT, start=3, end=5, original="上涨", replacement="下跌"),
        dict(EDIT, start=1, end=3, original="今天", replacement="昨日"),
    ]
    terms = [
        dict(CANDIDATE, text="可买", candidates=["不可买"]),
        dict(CANDIDATE, text="美元", candidates=["人民币"]),
        dict(CANDIDATE, text="甲", candidates=["乙"]),
        dict(CANDIDATE, text="可能企稳", candidates=["企稳"]),
        dict(CANDIDATE, text="看多", candidates=["看空"]),
        dict(CANDIDATE, text="下周", candidates=["本周"]),
        dict(CANDIDATE, text="大约企稳", candidates=["大约站稳"]),
    ]
    segment = dict(SEGMENT, corrected_text=line.text, edits=edits, uncertain_terms=terms)
    result = project_evidence(
        line, VERSION, LINE.raw_version_id, LINE.anchor_id, "simulated", segment
    )
    assert result is not None
    body = result.model_dump()
    assert [e["attention"] for e in body["edits"]] == [True, True]
    assert [e["attention"] for e in body["uncertain_terms"]] == [
        True,
        True,
        False,
        True,
        True,
        True,
        False,
    ]
    assert all("attention" not in edit for edit in edits)


def test_evidence_requires_matching_versions_anchor_and_source() -> None:
    line = Line(**LINE.model_dump(), raw_text=RAW)
    for key, raw, anchor, source in [
        (uuid4(), LINE.raw_version_id, LINE.anchor_id, "model"),
        (VERSION, uuid4(), LINE.anchor_id, "model"),
        (VERSION, LINE.raw_version_id, uuid4(), "model"),
        (VERSION, LINE.raw_version_id, LINE.anchor_id, "unknown"),
        (VERSION, LINE.raw_version_id, LINE.anchor_id, "legacy"),
    ]:
        assert project_evidence(line, key, raw, anchor, source, SEGMENT) is None


@pytest.mark.parametrize(
    "segment",
    [
        None,
        dict(SEGMENT, segment_ref=str(uuid4())),
        dict(SEGMENT, unexpected={}),
        dict(SEGMENT, corrected_text="旧版"),
        dict(SEGMENT, edits=[dict(EDIT, start=False)]),
        dict(SEGMENT, edits=[dict(EDIT, end=3)]),
        dict(SEGMENT, edits=[dict(EDIT, original="错词")]),
        dict(SEGMENT, edits=[dict(EDIT, replacement="错误重放")]),
        dict(SEGMENT, edits=[EDIT, EDIT]),
        dict(SEGMENT, edits=[dict(EDIT, attention=True)]),
        dict(SEGMENT, uncertain_terms=[dict(CANDIDATE, candidates=[None])]),
        dict(SEGMENT, uncertain_terms=[CANDIDATE] * 201),
    ],
)
def test_invalid_evidence_is_omitted_in_full(segment: object) -> None:
    line = Line(**LINE.model_dump(), raw_text=RAW)
    assert (
        project_evidence(line, VERSION, LINE.raw_version_id, LINE.anchor_id, "model", segment)
        is None
    )
