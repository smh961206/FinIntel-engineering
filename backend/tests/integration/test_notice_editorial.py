"""临时 PG17 文案巡检。复用外层回滚事务，各例独立，全部文本和身份均为合成。"""

import asyncio
import os
from datetime import datetime, timedelta
from uuid import uuid4, uuid5

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_notice_pipeline import _fixture
from test_notices import API, ORIGIN, _app

from finintel import notice_api, notice_editorial, notices
from finintel.db.base import JsonObject
from finintel.db.models import (
    Document,
    DocumentVersion,
    LiveSession,
    NoticeObservation,
    Notification,
    Report,
    Setting,
    TimelineEntry,
)
from finintel.notice_editorial import editorial_signals
from finintel.notices import sync_notices

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]
SECOND = timedelta(seconds=1)
TIMELINE = "本窗主播讨论合成样本甲，未给出数据、来源或口径。"
SUMMARY = "直播中主播提及合成样本乙。"
RAW = "本窗主播讨论合成原文丙，未给出数据、来源或口径。"


@pytest.fixture(autouse=True)
def _watermarks(monkeypatch: pytest.MonkeyPatch) -> None:
    # 同库的采集巡检也会初始化文案启用时间，各用例需要独立的首次扫描。
    monkeypatch.setattr(notice_editorial, "START", f"fixture.start.{uuid4()}")
    key = f"fixture.heartbeat.{uuid4()}"
    monkeypatch.setattr(notices, "HEARTBEAT_KEY", key)
    monkeypatch.setattr(notice_api, "HEARTBEAT_KEY", key)


async def _publish(
    db: AsyncSession,
    doc: Document,
    when: datetime,
    *,
    entries: tuple[tuple[str, str], ...] = (),
    payload: JsonObject | None = None,
    schema: str = "timeline-live-v1",
    origin: str = "ai",
) -> None:
    db.add(doc)
    await db.flush()
    previous = (
        await db.get(DocumentVersion, doc.current_version_id) if doc.current_version_id else None
    )
    version = DocumentVersion(
        document_id=doc.id,
        revision=previous.revision + 1 if previous else 1,
        parent_version_id=doc.current_version_id,
        origin=origin,
        schema_version=schema,
        input_hash=uuid4().hex * 2,
        body=RAW,
        payload={"simulated": False} if payload is None else payload,
        created_at=when,
    )
    db.add(version)
    await db.flush()
    doc.current_version_id = version.id
    for position, (heading, text) in enumerate(entries):
        db.add(
            TimelineEntry(
                timeline_version_id=version.id,
                entry_key=uuid5(doc.id, str(position)),
                position=position,
                part_no=1,
                start_ms=position * 1000,
                end_ms=(position + 1) * 1000,
                heading=heading,
                summary=text,
                state="closed",
            )
        )
    await db.flush()


async def _register(db: AsyncSession, live: LiveSession, doc: Document) -> None:
    db.add(doc)
    await db.flush()
    db.add(
        Report(
            document_id=doc.id,
            content_id=live.content_id,
            kind="live_transcript",
            report_key=f"transcript_final_v1:{live.id}",
        )
    )
    await db.flush()


def _report(live: LiveSession, text: str = SUMMARY, **overrides: object) -> JsonObject:
    anchor = str(uuid4())
    return {
        "simulated": False,
        "view": {
            "session_id": str(live.id),
            "content_id": str(live.content_id),
            "version": uuid4().hex,
            "partial": False,
            "simulated": False,
            "title": "测试总结",
            "brief": {"heading": "摘要", "text": "博主介绍了行业动态。", "anchor_ids": [anchor]},
            "sections": [
                {"heading": "行情", "text": text, "anchor_ids": [anchor]},
                {"heading": "逐字稿摘录", "text": RAW, "anchor_ids": [anchor]},
            ],
            "citations": [
                {
                    "anchor_id": anchor,
                    "raw_version_id": str(uuid4()),
                    "corrected_version_id": None,
                    "start_ms": 0,
                    "end_ms": 1000,
                    "precision": "SEGMENT",
                    "raw_text": RAW,
                    "text": RAW,
                }
            ],
            "gaps": [],
            "transcribed_bps": 10000,
            "limitations": [],
            **overrides,
        },
    }


async def _scan(db: AsyncSession, now: datetime) -> dict[str, Notification]:
    signals = await editorial_signals(db, now)
    await sync_notices(db, signals, now, prefix="editorial:")
    rows = await db.scalars(
        select(Notification)
        .where(
            Notification.incident_key.startswith("editorial:"), Notification.resolved_at.is_(None)
        )
        .execution_options(populate_existing=True)
    )
    return {row.reason: row for row in rows}


def test_current_copy_only_in_authenticated_visible_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    # 外层回滚事务内不能切换连接隔离级别。HTTP 读取沿用同一事务的保存点。
    async def use_savepoint(db: AsyncSession) -> None:
        await db.connection()

    monkeypatch.setattr(notice_api, "page_snapshot", use_savepoint)
    asyncio.run(_detail())


async def _detail() -> None:
    async with _fixture() as (database, db, live, now):
        assert await editorial_signals(db, now) == []
        timeline = Document(content_id=live.content_id, kind="timeline")
        report = Document(content_id=live.content_id, kind="report")
        await _publish(
            db,
            timeline,
            now,
            entries=(("互动", TIMELINE), ("提问", f"博主转述：“{RAW}”"), ("逐字稿摘录", RAW)),
            origin="system",
        )
        await _register(db, live, report)
        await _publish(db, report, now, schema="transcript_final_v1", payload=_report(live))
        rows = await _scan(db, now + SECOND)
        assert set(rows) == {"EDITORIAL_TIMELINE", "EDITORIAL_SUMMARY"}
        first, second = rows["EDITORIAL_TIMELINE"], rows["EDITORIAL_SUMMARY"]
        assert await _scan(db, now + 2 * SECOND) == rows
        for doc, row in ((timeline, first), (report, second)):
            assert row.incident_key == f"editorial:{doc.id}"
            assert row.target == "live"
            assert row.object_id == live.id
            assert row.occurrences == row.revision == 1
            cache = await db.get(NoticeObservation, row.incident_key)
            assert cache
            assert "合成样本" not in str(cache.data) + row.title + row.body
            assert RAW not in str(cache.data) + row.title + row.body

        app = _app(database)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN}
            ) as client,
        ):
            path = f"{API}/{first.id}"
            assert (await client.get(path)).status_code == 401
            assert (await client.get("/api/v1/session")).status_code == 200
            listing = await client.get(API, params={"filter": "active"})
            assert listing.status_code == 200
            assert {str(first.id), str(second.id)} <= {r["id"] for r in listing.json()["items"]}
            assert "quality_issues" not in listing.text
            assert "合成样本" not in listing.text
            for row, title, text, count in (
                (first, "互动", TIMELINE, 3),
                (second, "行情", SUMMARY, 1),
            ):
                detail = await client.get(f"{API}/{row.id}")
                assert detail.status_code == 200
                assert detail.headers["cache-control"] == "no-store"
                assert RAW not in detail.text
                (issue,) = detail.json()["quality_issues"]
                assert issue["location"]
                assert (issue["heading"], issue["text"]) == (title, text)
                reasons = issue["reasons"]
                assert len(reasons) == len(set(reasons)) == count
                assert all(any("\u4e00" <= c <= "\u9fff" for c in r) for r in reasons)

            # 缓存与当前版本不一致时，在下一轮巡检之前就必须拒绝原文。
            await _publish(db, timeline, now + 3 * SECOND, entries=(("修订", "博主回答提问。"),))
            stale = await client.get(path)
            assert stale.status_code == 200
            assert not stale.json().get("quality_issues")
            assert TIMELINE not in stale.text
            assert await _scan(db, now + 4 * SECOND) == {"EDITORIAL_SUMMARY": second}
            resolved = await client.get(path)
            assert resolved.json()["resolved_at"]
            assert not resolved.json().get("quality_issues")
            db.add(Setting(key=f"history.deleted.live.{live.id}", value={"hidden": True}))
            await db.flush()
            hidden = await client.get(f"{API}/{second.id}")
            assert hidden.json()["object_id"] is None
            assert not hidden.json().get("quality_issues")
            assert SUMMARY not in hidden.text
            assert await _scan(db, now + 5 * SECOND) == {}


def test_skip_history_simulations_manual_edits_unrelated_and_invalid_reports() -> None:
    asyncio.run(_exclude())


async def _exclude() -> None:
    async with _fixture() as (_, db, live, now):
        timeline = Document(content_id=live.content_id, kind="timeline")
        entries = (("互动", TIMELINE),)
        await _publish(db, timeline, now - SECOND, entries=entries)
        assert await editorial_signals(db, now) == []
        assert await editorial_signals(db, now + SECOND) == []
        for origin, schema, payload in (
            ("human", "timeline-live-v1", {"simulated": False}),
            ("source", "timeline-live-v1", {"simulated": False}),
            ("ai", "timeline-offline-v1", {"simulated": False}),
            ("ai", "timeline-live-v1", {"simulated": True}),
            ("ai", "timeline-live-v1", {}),
            ("ai", "timeline-live-v1", {"simulated": "false"}),
        ):
            await _publish(
                db, timeline, now, entries=entries, origin=origin, schema=schema, payload=payload
            )
            assert await editorial_signals(db, now + 2 * SECOND) == []
        transcript = Document(content_id=live.content_id, kind="transcript")
        await _publish(db, transcript, now, schema="transcript_final_v1", payload=_report(live))
        report = Document(content_id=live.content_id, kind="report")
        await _publish(db, report, now, schema="transcript_final_v1", payload=_report(live))
        assert await editorial_signals(db, now + 3 * SECOND) == []
        await _register(db, live, report)
        await _publish(
            db, report, now, schema="transcript_final_v1", payload=_report(live), origin="system"
        )
        assert await editorial_signals(db, now + 3 * SECOND) == []
        for data in (
            _report(live, session_id=str(uuid4())),
            _report(live, content_id=str(uuid4())),
            _report(live, simulated=True),
            {**_report(live), "simulated": True},
            {"simulated": False, "view": {"title": TIMELINE}},
            _report(live, f"博主转述：“{RAW}”"),
        ):
            await _publish(db, report, now, schema="transcript_final_v1", payload=data)
            assert await editorial_signals(db, now + 3 * SECOND) == []


def test_pending_changed_copy_does_not_resolve_between_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notice_editorial, "BATCH_SIZE", 1)
    asyncio.run(_batches())


async def _batches() -> None:
    async with _fixture() as (_, db, live, now):
        assert await editorial_signals(db, now) == []
        timeline = Document(content_id=live.content_id, kind="timeline")
        report = Document(content_id=live.content_id, kind="report")
        await _register(db, live, report)
        for generation in (0, 1):
            stamp = now + generation * 3 * SECOND
            await _publish(db, timeline, stamp, entries=(("互动", TIMELINE + str(generation)),))
            await _publish(
                db,
                report,
                stamp,
                schema="transcript_final_v1",
                payload=_report(live, SUMMARY + str(generation)),
            )
            partial = await _scan(db, stamp + SECOND)
            assert sorted(row.occurrences for row in partial.values()) == (
                [1] if not generation else [1, 2]
            )
            complete = await _scan(db, stamp + 2 * SECOND)
            assert len(complete) == 2
            assert all(row.occurrences == generation + 1 for row in complete.values())


def test_inherited_topics_and_rule_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    asyncio.run(_inherited(monkeypatch))


async def _inherited(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _fixture() as (_, db, live, now):
        doc = Document(content_id=live.content_id, kind="timeline")
        old = (("互动", TIMELINE),)
        await _publish(db, doc, now - SECOND, entries=old)
        assert await editorial_signals(db, now) == []
        await _publish(db, doc, now, entries=(*old, ("新话题", "博主回应。")))
        assert await _scan(db, now + SECOND) == {}
        await _publish(db, doc, now + SECOND, entries=(*old, ("新话题", SUMMARY)))
        item = (await _scan(db, now + 2 * SECOND))["EDITORIAL_TIMELINE"]
        assert item.incident_key
        issues = await notice_editorial.editorial_detail(db, item.incident_key, live.id)
        assert issues
        assert len(issues) == 1
        assert issues[0].location == "时间轴第 2 条 · 场次偏移 00:00:01"
        assert issues[0].text == SUMMARY
        monkeypatch.setattr(notice_editorial, "RULE_REVISION", 2)
        assert await notice_editorial.editorial_detail(db, item.incident_key, live.id) is None
        assert (await _scan(db, now + 3 * SECOND))["EDITORIAL_TIMELINE"].occurrences == 1
        assert await notice_editorial.editorial_detail(db, item.incident_key, live.id) == issues


def test_detail_limit_and_same_findings_on_new_version() -> None:
    asyncio.run(_unchanged())


async def _unchanged() -> None:
    async with _fixture() as (_, db, live, now):
        assert await editorial_signals(db, now) == []
        timeline = Document(content_id=live.content_id, kind="timeline")
        entries = tuple((f"互动{i}", TIMELINE) for i in range(21))
        await _publish(db, timeline, now, entries=entries)
        first = (await _scan(db, now + SECOND))["EDITORIAL_TIMELINE"]
        key = f"editorial:{timeline.id}"
        issues = await notice_editorial.editorial_detail(db, key, live.id)
        assert issues
        assert [issue.heading for issue in issues] == [heading for heading, _ in entries[:20]]
        assert await notice_editorial.editorial_detail(db, key, uuid4()) is None
        # 只新增正常内容，更新版本指针后仍可看原有问题，不增加通知次数。
        await _publish(db, timeline, now + 2 * SECOND, entries=(*entries, ("新话题", "博主回应。")))
        second = (await _scan(db, now + 3 * SECOND))["EDITORIAL_TIMELINE"]
        assert second.id == first.id
        assert second.occurrences == second.revision == 1
        assert await notice_editorial.editorial_detail(db, key, live.id) == issues
