"""UI-029 合成测试。通知过滤使用真实 SQL，事务并发另交临时 PG17 验证。"""

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from pydantic import ValidationError
from sqlalchemy import Table, create_engine, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from finintel import notice_read
from finintel.db.models import ApiIdempotency, Notification
from finintel.db.session import Database
from finintel.notice_api import build_notice_router
from finintel.notice_read import (
    NotificationReadBatchRequest,
    apply_batch,
    batch_receipt,
    prepare_batch,
)

NOW = datetime(2026, 12, 28, tzinfo=UTC)


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def item(*, active: bool = True, read: bool = False) -> Notification:
    uid = uuid4()
    return Notification(
        id=uid,
        dedup_key=str(uid),
        incident_key=str(uid),
        severity="critical",
        title="费用待核对",
        body="请核对预留",
        target="billing",
        reason="UNKNOWN",
        revision=1,
        occurrences=1,
        created_at=NOW,
        changed_at=NOW,
        last_seen_at=NOW,
        read_at=NOW if read else None,
        resolved_at=None if active else NOW,
    )


@pytest.mark.parametrize("revision", [0, -1, True, "1", 1.2])
def test_only_exact_versions(revision: object) -> None:
    with pytest.raises(ValidationError):
        NotificationReadBatchRequest.model_validate(
            {"mode": "selected", "filter": "all", "items": [{"id": uuid4(), "revision": revision}]}
        )


def test_reject_duplicate_ids_and_beyond_page_limit() -> None:
    uid = uuid4()
    for ids in ([uid, uid], [uuid4() for _ in range(101)]):
        with pytest.raises(ValidationError):
            NotificationReadBatchRequest.model_validate(
                {
                    "mode": "selected",
                    "filter": "active",
                    "items": [{"id": key, "revision": i + 1} for i, key in enumerate(ids)],
                }
            )


def test_session_and_csrf_rechecked_on_every_request() -> None:
    asyncio.run(check_session())


async def check_session() -> None:
    app = FastAPI()
    database = Mock(spec=Database)
    authenticated = False

    async def session() -> None:
        if not authenticated:
            raise HTTPException(401)

    async def csrf() -> None:
        raise HTTPException(403)

    app.include_router(
        build_notice_router(database, digest, require_session=session, require_csrf=csrf)
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Idempotency-Key": "fixture"},
    ) as client:
        base = "/notifications/read-batches"
        for expected in (401, 403):
            assert (
                await client.post(base + "/prepare", json={"filter": "all", "mode": "all"})
            ).status_code == expected
            assert (await client.post(f"{base}/{uuid4()}/apply")).status_code == expected
            if not authenticated:
                assert (await client.get(base + "/receipt")).status_code == 401
            authenticated = True
    assert not database.mock_calls


@pytest.fixture
def batch_store(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[Session, AsyncMock, ApiIdempotency, AsyncMock]]:
    engine = create_engine(
        "sqlite://", execution_options={"schema_translate_map": {"finintel": None}}
    )
    assert isinstance(Notification.__table__, Table)
    Notification.__table__.create(engine)
    with Session(engine, expire_on_commit=False) as store:
        db = AsyncMock(spec=AsyncSession)
        db.execute.side_effect = store.execute
        db.scalars.side_effect = store.scalars
        db.flush.side_effect = store.flush
        record = ApiIdempotency(expires_at=datetime.now(UTC) + timedelta(days=7))
        db.scalar.return_value = record
        db.get.return_value = record
        notify = AsyncMock()
        monkeypatch.setattr(notice_read, "notify_change", notify)
        yield store, db, record, notify
    engine.dispose()


def test_snapshot_and_replay(
    batch_store: tuple[Session, AsyncMock, ApiIdempotency, AsyncMock],
) -> None:
    asyncio.run(exercise(*batch_store))


async def exercise(
    store: Session, db: AsyncMock, record: ApiIdempotency, notify: AsyncMock
) -> None:
    active = [item() for _ in range(103)]
    resolved, read, legacy = item(active=False), item(read=True), item()
    legacy.incident_key = None
    store.add_all([*active, resolved, read, legacy])
    store.flush()
    request = NotificationReadBatchRequest.model_validate({"mode": "all", "filter": "active"})
    receipt = await prepare_batch(db, digest, "key", request)
    assert receipt.total == 103
    assert receipt.status == "prepared"
    assert receipt.skipped_ids == []
    notify.assert_not_awaited()
    assert all(row.read_at is None for row in active)
    late = item()
    store.add(late)
    active[0].revision += 1
    active[0].occurrences += 1
    active[1].resolved_at = NOW
    store.delete(active[2])
    store.flush()
    record.request_digest = db.scalar.await_args.args[0].compile().params["request_digest"]
    db.scalar.return_value = None
    assert await prepare_batch(db, digest, "key", request) == receipt
    with pytest.raises(HTTPException) as conflict:
        await prepare_batch(
            db,
            digest,
            "key",
            NotificationReadBatchRequest.model_validate({"mode": "all", "filter": "all"}),
        )
    assert conflict.value.status_code == 409
    with pytest.raises(HTTPException) as mismatched:
        await apply_batch(db, digest, "key", uuid4())
    assert mismatched.value.status_code == 409
    done = await apply_batch(db, digest, "key", receipt.batch_id)
    assert done.status == "applied"
    assert done.total == 103
    assert done.updated == 100
    assert set(done.skipped_ids) == {r.id for r in active[:3]}
    assert all(row.read_at is None for row in [active[0], active[1], late, legacy, resolved])
    assert read.read_at == NOW
    assert read.revision == 1
    assert all(
        row.read_at
        and row.revision == 2
        and row.resolved_at is None
        and row.severity == "critical"
        and row.reason == "UNKNOWN"
        for row in active[3:]
    )
    assert notify.await_count == 100
    active[3].revision += 1
    active[3].read_at = None
    assert await apply_batch(db, digest, "key", receipt.batch_id) == done
    assert active[3].read_at is None
    assert notify.await_count == 100
    assert len(store.scalars(select(Notification)).all()) == 106
    record.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    with pytest.raises(HTTPException) as expired:
        await apply_batch(db, digest, "key", receipt.batch_id)
    assert expired.value.status_code == 409


def test_mixed_selection_only_marks_matching_versions(
    batch_store: tuple[Session, AsyncMock, ApiIdempotency, AsyncMock],
) -> None:
    store, db, record, notify = batch_store
    chosen, stale, read, other, hidden = item(), item(), item(read=True), item(), item(active=False)
    store.add_all([chosen, stale, read, other, hidden])
    store.flush()
    store.refresh(read)
    original_read_at = read.read_at
    assert original_read_at is not None
    request = NotificationReadBatchRequest.model_validate(
        {
            "mode": "selected",
            "filter": "active",
            "items": [
                {"id": row.id, "revision": 2 if row is stale else 1}
                for row in [chosen, stale, read, hidden]
            ],
        }
    )
    receipt = asyncio.run(prepare_batch(db, digest, "key", request))
    assert receipt.total == 4
    assert asyncio.run(batch_receipt(db, digest, "key")) == receipt
    # 客户端猜测未来版本或准备时不可见，即使稍后匹配也不得纳入。
    stale.revision += 1
    hidden.resolved_at = None
    store.flush()
    result = asyncio.run(apply_batch(db, digest, "key", receipt.batch_id))
    assert result.updated == 1
    assert result.already_read == 1
    assert set(result.skipped_ids) == {stale.id, hidden.id}
    assert chosen.revision == 2
    assert chosen.read_at is not None
    assert read.revision == 1
    assert read.read_at == original_read_at
    assert all(row.read_at is None for row in [stale, other, hidden])
    assert asyncio.run(batch_receipt(db, digest, "key")) == result
    notify.assert_awaited_once_with(db, chosen)
    assert record.response_body
    assert record.response_body["targets"] == {}
    assert chosen.body not in str(record.response_body)
    db.get.return_value = None
    with pytest.raises(HTTPException) as absent:
        asyncio.run(batch_receipt(db, digest, "missing"))
    assert absent.value.status_code == 404
    with pytest.raises(HTTPException) as unknown:
        asyncio.run(apply_batch(db, digest, "missing", receipt.batch_id))
    assert unknown.value.status_code == 404
    notify.assert_awaited_once()


@pytest.mark.parametrize("scope", ["all", "active", "unread", "resolved"])
def test_all_filters_span_pages_and_zero_matches(
    scope: str, batch_store: tuple[Session, AsyncMock, ApiIdempotency, AsyncMock]
) -> None:
    store, db, _, notify = batch_store
    request = NotificationReadBatchRequest.model_validate({"mode": "all", "filter": scope})
    receipt = asyncio.run(prepare_batch(db, digest, "empty", request))
    assert receipt.total == 0
    active = [item() for _ in range(101)]
    history = [item(active=False) for _ in range(101)]
    read = [item(read=True), item(read=True, active=False)]
    legacy = item()
    legacy.incident_key = None
    store.add_all([*active, *history, *read, legacy])
    store.flush()
    zero = asyncio.run(apply_batch(db, digest, "empty", receipt.batch_id))
    assert zero.updated == 0
    assert zero.status == "applied"
    notify.assert_not_awaited()
    expected = {"active": active, "resolved": history}.get(scope, [*active, *history, legacy])
    receipt = asyncio.run(prepare_batch(db, digest, "full", request))
    assert receipt.total == len(expected)
    # 另一终端先读或读后又标回未读，本批次的版本均已过时。
    expected[0].read_at = NOW
    expected[0].revision += 1
    expected[1].revision += 2
    store.flush()
    done = asyncio.run(apply_batch(db, digest, "full", receipt.batch_id))
    assert done.updated == len(expected) - 2
    assert done.already_read == 0
    assert set(done.skipped_ids) == {row.id for row in expected[:2]}
    assert expected[1].read_at is None
    assert all(row.read_at is not None and row.revision == 2 for row in expected[2:])
    assert all(row.revision == 1 for row in set([*active, *history, *read, legacy]) - set(expected))
    assert notify.await_count == done.updated


@pytest.mark.parametrize("completed", [False, True], ids=["prepared", "applied"])
def test_same_id_changed_revision_and_expiry_never_refresh_scope(
    completed: bool, batch_store: tuple[Session, AsyncMock, ApiIdempotency, AsyncMock]
) -> None:
    store, db, record, notify = batch_store
    row = item()
    store.add(row)
    store.flush()

    def selection(revision: int) -> NotificationReadBatchRequest:
        return NotificationReadBatchRequest.model_validate(
            {"mode": "selected", "filter": "all", "items": [{"id": row.id, "revision": revision}]}
        )

    request = selection(1)
    receipt = asyncio.run(prepare_batch(db, digest, "original", request))
    record.request_digest = db.scalar.await_args.args[0].compile().params["request_digest"]
    db.scalar.return_value = None
    if completed:
        receipt = asyncio.run(apply_batch(db, digest, "original", receipt.batch_id))
        assert receipt.updated == 1
        row.read_at = None  # 用户标回未读
    row.revision += 1
    store.flush()
    newer = selection(row.revision)
    with pytest.raises(HTTPException) as conflict:
        asyncio.run(prepare_batch(db, digest, "original", newer))
    assert conflict.value.status_code == 409
    assert asyncio.run(prepare_batch(db, digest, "original", request)) == receipt
    assert asyncio.run(batch_receipt(db, digest, "original")) == receipt

    record.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert record.response_body is not None
    record.response_body["receipt"]["expires_at"] = record.expires_at.isoformat()
    with pytest.raises(HTTPException) as expired_read:
        asyncio.run(batch_receipt(db, digest, "original"))
    with pytest.raises(HTTPException) as expired_prepare:
        asyncio.run(prepare_batch(db, digest, "original", request))
    with pytest.raises(HTTPException) as expired_apply:
        asyncio.run(apply_batch(db, digest, "original", receipt.batch_id))
    assert expired_read.value.status_code == expired_prepare.value.status_code == 409
    assert expired_apply.value.status_code == 409
    assert row.read_at is None
    assert notify.await_count == int(completed)

    # 重新确认只认新批次的键与编号，混用旧确认不能改变新版本。
    replacement = ApiIdempotency(expires_at=datetime.now(UTC) + timedelta(days=7))
    db.get.return_value = db.scalar.return_value = replacement
    fresh = asyncio.run(prepare_batch(db, digest, "new", newer))
    assert fresh.batch_id != receipt.batch_id
    with pytest.raises(HTTPException) as mismatch:
        asyncio.run(apply_batch(db, digest, "new", receipt.batch_id))
    assert mismatch.value.status_code == 409
    assert row.read_at is None
    result = asyncio.run(apply_batch(db, digest, "new", fresh.batch_id))
    assert result.updated == 1
    assert store.scalar(select(Notification.read_at).where(Notification.id == row.id)) is not None
    assert notify.await_count == int(completed) + 1


def test_abandoned_confirmation_never_applies_or_renews_on_reopen(
    batch_store: tuple[Session, AsyncMock, ApiIdempotency, AsyncMock],
) -> None:
    store, db, _, notify = batch_store
    initial, read, resolved = item(), item(read=True), item(active=False)
    store.add_all([initial, read, resolved])
    store.flush()
    request = NotificationReadBatchRequest.model_validate({"mode": "all", "filter": "active"})
    records: dict[str, ApiIdempotency] = {}

    def claim(statement: Mock) -> ApiIdempotency | None:
        values = statement.compile().params
        key = values["idempotency_key"]
        if key in records:
            return None
        records[key] = ApiIdempotency(**values)
        return records[key]

    db.scalar.side_effect = claim
    db.get.side_effect = lambda model, scope, **kwargs: records.get(scope[2])
    with patch.object(notice_read, "datetime") as clock:
        clock.now.return_value = NOW
        abandoned = asyncio.run(prepare_batch(db, digest, "cancel", request))
        assert abandoned.total == 1
        assert abandoned.expires_at == NOW + timedelta(days=7)
        late = item()
        store.add(late)
        store.flush()
        # 关闭窗口没有 apply。再次打开同一筛选使用新键，各自的快照独立。
        clock.now.return_value = abandoned.expires_at - timedelta(microseconds=1)
        assert asyncio.run(prepare_batch(db, digest, "cancel", request)) == abandoned
        fresh = asyncio.run(prepare_batch(db, digest, "reopen", request))
        assert fresh.batch_id != abandoned.batch_id
        assert fresh.total == 2
        assert len(records) == 2
        assert asyncio.run(batch_receipt(db, digest, "cancel")) == abandoned
        db.scalars.assert_not_awaited()
        db.flush.assert_not_awaited()
        notify.assert_not_awaited()
        assert not store.dirty
        assert all(row.read_at is None and row.revision == 1 for row in (initial, late, resolved))
        assert read.read_at == NOW
        # 到期时刻本身即失效。临界点前读回执或重试准备不能延长旧有效期。
        clock.now.return_value = abandoned.expires_at
        with pytest.raises(HTTPException) as expired:
            asyncio.run(apply_batch(db, digest, "cancel", abandoned.batch_id))
        assert expired.value.status_code == 409
        db.scalars.assert_not_awaited()
        notify.assert_not_awaited()
        assert asyncio.run(batch_receipt(db, digest, "reopen")) == fresh
        done = asyncio.run(apply_batch(db, digest, "reopen", fresh.batch_id))
        assert done.updated == 2
        assert notify.await_count == 2
        assert all(row.read_at and row.revision == 2 for row in (initial, late))
        assert all(
            row.resolved_at is None and row.severity == "critical" for row in (initial, late)
        )
        assert resolved.read_at is None
        assert read.read_at == NOW
