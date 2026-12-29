"""M2-01 临时 PG17 的单 BV 复查。每个合成账号仅一份投稿，无正式分 P 表和消费者。"""

import asyncio
import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from copy import copy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_runtime_integration import database, runtime_for

from finintel.auth.platform_sessions import SessionBlocked, Unauthorized
from finintel.auth.poll_errors import Limited
from finintel.collection.bili_part_intents import BiliPartIntent
from finintel.collection.bili_parts import (
    BiliManifest,
    BiliManifestPage,
    BiliPartState,
    BiliVideo,
    PartChange,
)
from finintel.collection.bili_refresh import (
    BiliCheckpoint,
    BiliDetail,
    BiliMediaInput,
    BiliRefreshTransaction,
    BiliTaskReceipt,
    BiliUnitBinding,
    refresh_bili_video,
)
from finintel.collection.bili_view import BiliViewObservation, read_bili_view
from finintel.collection.live_poll import Changed
from finintel.collection.monitor_dispatch import MonitorLimits
from finintel.collection.publication_poll import PublicationPoll
from finintel.db.models import (
    Content,
    Creator,
    DomainEvent,
    MonitorCursor,
    Outbox,
    PlatformAccount,
    Publication,
    PublicationVersion,
    Task,
)
from finintel.db.session import Database
from finintel.runtime.service import TaskDraft, TaskRuntime
from monitor_fixture import build
from test_bili_refresh import START, manifest
from test_bili_view import detail, observed

pytestmark = [pytest.mark.integration]


@dataclass
class Transaction:
    tx: AsyncSession
    runtime: TaskRuntime
    video: BiliVideo
    publication: Publication
    cursor: MonitorCursor
    current: BiliCheckpoint | None
    fault: str
    before_commit: Callable[[], Awaitable[None]] | None
    registered: int = 0

    async def unit_bindings(self, cids: frozenset[str]) -> dict[str, BiliUnitBinding]:
        # 只有这个合成账号的子内容用 cid 作固定标识。独立于版本内的历史映射。
        rows = await self.tx.scalars(
            select(Content)
            .where(
                Content.creator_id == self.publication.creator_id,
                Content.id != self.publication.content_id,
                Content.title.in_(cids),
            )
            .with_for_update()
        )
        result = {cid: BiliUnitBinding(self.video, cid, None, "NEW") for cid in cids}
        for row in rows:
            assert result[row.title].status == "NEW"
            result[row.title] = BiliUnitBinding(
                self.video,
                row.title,
                row.id,
                "SUPPRESSED" if row.archived_at else "MERGED" if row.merged_into_id else "ACTIVE",
            )
        return result

    async def append_version(
        self, snapshot_id: UUID, snapshot: BiliCheckpoint, changes: tuple[PartChange, ...]
    ) -> None:
        for change in changes:
            if "ADDED" in change.kinds:
                self.tx.add(
                    Content(
                        id=dict(snapshot.units)[change.cid],
                        creator_id=self.publication.creator_id,
                        kind="video",
                        state="active",
                        title=change.cid,
                    )
                )
        revision = self.cursor.cursor_data["revision"] + 1
        self.tx.add(
            PublicationVersion(
                id=snapshot_id,
                publication_id=self.publication.id,
                revision=revision,
                title=self.video.bvid,
                observed_at=snapshot.state.last_success_at,
                source_hash=snapshot.state.manifest.manifest_hash,
                metadata_json={
                    "state": snapshot.state.model_dump(mode="json"),
                    "units": [[cid, str(uid)] for cid, uid in snapshot.units],
                    "changes": {change.cid: list(change.kinds) for change in changes},
                },
            )
        )
        await self.tx.flush()
        if self.fault == "version":
            raise RuntimeError(self.fault)
        self.cursor.cursor_data = {**self.cursor.cursor_data, "revision": revision}

    async def ensure_task(
        self, key: BiliMediaInput, intent: BiliPartIntent
    ) -> BiliTaskReceipt | None:
        assert intent.unit_id == key.unit_id
        draft = TaskDraft(
            kind="runtime.fake",
            queue="batch_analysis",
            workflow_key="runtime_test",
            workflow_version=intent.workflow_version,
            scope_key=str(intent.unit_id),
            content_id=intent.unit_id,
            node_id=intent.action,
            config_signature=intent.config_signature,
            semantic_inputs={
                "bvid": intent.video.bvid,
                "cid": intent.cid,
                "media_sha256": intent.media_sha256,
            },
            input_manifest={"snapshot_id": str(intent.snapshot_id), "fanout": intent.fanout_key},
        )
        result = await self.runtime.create_task(draft)
        task = await self.tx.get(Task, result.task.id)
        assert task
        assert task.content_id
        assert task.idempotency_key == draft.idempotency_key()
        assert task.state == "QUEUED"
        assert task.dispatch_generation == 1
        data = task.input_manifest
        inputs = data["semantic_inputs"]
        assert inputs["bvid"] == self.video.bvid
        assert inputs["cid"] == intent.cid
        assert data["node_id"] == intent.action
        outbox = await self.tx.scalar(select(Outbox).where(Outbox.dedup_key == f"{task.id}:1"))
        assert outbox
        assert outbox.topic == "task.dispatch"
        assert outbox.payload == {"task_id": str(task.id), "dispatch_generation": 1}
        actual = BiliMediaInput(
            task.content_id,
            inputs["media_sha256"],
            data["workflow_version"],
            data["config_signature"],
        )
        self.registered += 1
        if self.registered == 2:
            if self.fault == "outbox":
                raise RuntimeError(self.fault)
            if self.fault == "receipt":
                return None
        return BiliTaskReceipt(task.id, actual)

    async def advance(self, checkpoint: BiliCheckpoint) -> None:
        self.cursor.last_success_at = checkpoint.state.last_success_at
        await self.tx.flush()
        if self.before_commit:
            await self.before_commit()
        if self.fault == "cursor":
            raise RuntimeError(self.fault)


@dataclass
class Store:
    db: Database
    account: PlatformAccount
    video: BiliVideo
    pid: asyncio.Queue[int] = field(default_factory=asyncio.Queue)
    fault: str = ""
    before_commit: Callable[[], Awaitable[None]] | None = None

    @asynccontextmanager
    async def lock_video(self, target: BiliVideo) -> AsyncIterator[BiliRefreshTransaction]:
        assert target == self.video
        async with self.db.engine.begin() as conn:
            bound = copy(self.db)
            # 仅测试中复用实际运行时。每个内层 UnitOfWork 只能提交自己的保存点。
            bound.session_factory = async_sessionmaker(
                conn,
                autoflush=False,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            )
            async with bound.session_factory.begin() as tx:
                self.pid.put_nowait(
                    int((await tx.execute(text("SELECT pg_backend_pid()"))).scalar_one())
                )
                pub = await tx.scalar(
                    select(Publication)
                    .where(
                        Publication.platform == "bilibili",
                        Publication.external_id == target.bvid,
                    )
                    .with_for_update()
                )
                assert pub
                assert pub.account_id == self.account.id
                account = await tx.get(PlatformAccount, pub.account_id, with_for_update=True)
                assert account
                assert account.external_uid == target.owner_mid
                if account.archived_at or not account.publication_enabled:
                    raise ValueError("已停止作品监听")
                cursor = await tx.scalar(
                    select(MonitorCursor)
                    .where(
                        MonitorCursor.account_id == pub.account_id,
                        MonitorCursor.kind == "publication",
                    )
                    .with_for_update()
                )
                assert cursor
                version = await tx.scalar(
                    select(PublicationVersion)
                    .where(
                        PublicationVersion.publication_id == pub.id,
                    )
                    .order_by(PublicationVersion.revision.desc())
                    .limit(1)
                )
                current = None
                if version:
                    assert cursor.cursor_data["revision"] == version.revision
                    assert cursor.last_success_at
                    assert cursor.last_success_at >= version.observed_at
                    data = version.metadata_json
                    state = BiliPartState.model_validate_json(json.dumps(data["state"]))
                    assert state.manifest.manifest_hash == version.source_hash
                    current = BiliCheckpoint(
                        state.model_copy(update={"last_success_at": cursor.last_success_at}),
                        tuple((cid, UUID(uid)) for cid, uid in data["units"]),
                    )
                else:
                    assert not cursor.last_success_at
                    assert cursor.cursor_data["revision"] == 0
                yield Transaction(
                    tx,
                    runtime_for(bound),
                    target,
                    pub,
                    cursor,
                    current,
                    self.fault,
                    self.before_commit,
                )
        if self.fault == "ack":
            raise RuntimeError(self.fault)

    def parts(self, *ids: str, media: str | None = "a") -> BiliManifest:
        return manifest(*ids, video=self.video, media=media)

    async def refresh(
        self,
        detail: BiliDetail,
        minute: int,
        previous: BiliCheckpoint | None = None,
        *,
        config: str = "fixture",
    ) -> BiliCheckpoint:
        async def read(video: BiliVideo) -> tuple[BiliDetail, datetime]:
            assert video == self.video
            lane, lease = await build(MonitorLimits(2, 50, 60, 0, 5))
            poll = PublicationPoll(self.db, lane)

            async def page[T](item: T) -> T:
                async def fetch(state: bytes) -> T:
                    assert state == b"fixture"
                    return item

                return await poll.read_page(self.account, "bili_video", lease, fetch)

            observed = START + timedelta(minutes=minute)
            if isinstance(detail, tuple):
                return tuple([await page(item) for item in detail]), observed
            return await page(detail), observed

        return await refresh_bili_video(
            self.video,
            expected_success_at=previous.state.last_success_at if previous else None,
            store=self,
            stage_contract="fixture.v1",
            config_signature=config,
            read_detail=read,
        )

    async def verify(
        self,
        minute: int,
        versions: int,
        units: int,
        tasks: int,
        *,
        limited_at: datetime | None = None,
    ) -> set[UUID]:
        """独立连接读已提交结果。所有用例只登记合成任务，不派发或消费。"""
        async with self.db.session() as tx:
            cursor = await tx.scalar(
                select(MonitorCursor).where(
                    MonitorCursor.account_id == self.account.id,
                    MonitorCursor.kind == "publication",
                )
            )
            assert cursor
            data = dict(cursor.cursor_data)
            if limited_at is not None:
                assert datetime.fromisoformat(data.pop("limited_until")) > limited_at
            assert data == {"revision": versions, "source": "fixture"}
            assert cursor.last_success_at == (START + timedelta(minutes=minute) if minute else None)
            pub = await tx.scalar(
                select(Publication).where(Publication.account_id == self.account.id)
            )
            assert pub
            revisions = list(
                await tx.scalars(
                    select(PublicationVersion)
                    .where(
                        PublicationVersion.publication_id == pub.id,
                    )
                    .order_by(PublicationVersion.revision)
                )
            )
            assert [v.revision for v in revisions] == list(range(1, versions + 1))
            children = set(
                await tx.scalars(
                    select(Content.id).where(
                        Content.creator_id == pub.creator_id,
                        Content.id != pub.content_id,
                    )
                )
            )
            assert len(children) == units
            if revisions:
                assert children == {UUID(uid) for _, uid in revisions[-1].metadata_json["units"]}
            ledger = list(await tx.scalars(select(Task).where(Task.content_id.in_(children))))
            ids = {task.id for task in ledger}
            assert len(ids) == tasks
            assert all(task.input_manifest["runtime_handler"] == "fake" for task in ledger)
            assert all(
                UUID(task.input_manifest["snapshot_id"]) in {v.id for v in revisions}
                for task in ledger
            )
            # 此专项独占空库。连同孤立记录一起查，不用只返回匹配项的内连接。
            queued = set(await tx.scalars(select(Task.id)))
            envelopes = list(
                await tx.scalars(select(Outbox).where(Outbox.topic == "task.dispatch"))
            )
            events = list(
                await tx.scalars(select(DomainEvent).where(DomainEvent.topic == "task.updated"))
            )
            assert len(queued) == len(envelopes) == len(events)
            assert {e.dedup_key for e in envelopes} == {f"{uid}:1" for uid in queued}
            assert {e.object_id for e in events if e.payload["reason"] == "task_created"} == queued
            return ids


@asynccontextmanager
async def fixture() -> AsyncIterator[Store]:
    port = os.environ["PGPORT"]
    assert port.isdecimal()
    assert int(port) != 5432
    assert (
        os.environ["M004_APP_ASYNC_DSN"]
        == f"postgresql+psycopg://finintel_app@127.0.0.1:{port}/finintel"
    )
    db = database()
    try:
        video = BiliVideo(bvid=f"BV{uuid4().hex}", owner_mid=str(uuid4().int))
        owner = Creator(id=uuid4(), name="分 P 复查合成账号")
        account = PlatformAccount(
            id=uuid4(),
            creator_id=owner.id,
            platform="bilibili",
            external_uid=video.owner_mid,
            publication_enabled=True,
        )
        parent = Content(
            id=uuid4(), creator_id=owner.id, kind="video", state="active", title=video.bvid
        )
        async with db.session_factory.begin() as tx:
            tx.add(owner)
            await tx.flush()
            tx.add_all([account, parent])
            await tx.flush()
            tx.add(
                Publication(
                    creator_id=owner.id,
                    content_id=parent.id,
                    account_id=account.id,
                    platform="bilibili",
                    external_id=video.bvid,
                    canonical_url="https://example.invalid/",
                )
            )
            tx.add(
                MonitorCursor(
                    account_id=account.id,
                    kind="publication",
                    state="UNKNOWN",
                    cursor_data={"source": "fixture", "revision": 0},
                )
            )
        yield Store(db, account, video)
    finally:
        await db.dispose()


def test_full_pages_and_known_bv() -> None:
    async def run() -> None:
        async with fixture() as store:
            ids = [str(i) for i in range(1, 22)]
            full = store.parts(*ids)
            pages = tuple(
                BiliManifestPage(
                    provider="bilibili",
                    kind="VIDEO",
                    video=store.video,
                    declared_total=21,
                    parts=parts,
                    has_more=more,
                    source_revision="v1",
                )
                for parts, more in ((full.parts[:20], True), (full.parts[20:], False))
            )
            with pytest.raises(ValueError, match="分页未结束"):
                await store.refresh(pages[:1], 1)
            await store.verify(0, 0, 0, 0)
            initial = await store.refresh(pages, 1)
            tasks = await store.verify(1, 1, 21, 21)
            mixed = (pages[0], pages[1].model_copy(update={"source_revision": "v2"}))
            with pytest.raises(ValueError, match="来源版本冲突"):
                await store.refresh(mixed, 2, initial)
            assert await store.verify(1, 1, 21, 21) == tasks
            reversed_parts = store.parts(*reversed(ids))
            ordered = await store.refresh(reversed_parts, 2, initial)
            same = await store.refresh(reversed_parts, 3, ordered)
            assert same.units == initial.units
            assert await store.verify(3, 2, 21, 21) == tasks
            absent = await store.refresh(store.parts(*ids[:-1]), 4, same)
            assert await store.verify(4, 3, 21, 21) == tasks
            restored = await store.refresh(store.parts(*ids, "22"), 5, absent)
            assert dict(restored.units)["21"] == dict(initial.units)["21"]
            assert tasks < await store.verify(5, 4, 22, 22)

    asyncio.run(run())


@pytest.mark.parametrize("fault", ["version", "outbox", "receipt", "cursor", "ack"])
def test_atomic_registration(fault: str) -> None:
    async def run() -> None:
        async with fixture() as store:
            initial = await store.refresh(store.parts("1"), 1)
            first = await store.verify(1, 1, 1, 1)
            changed = store.parts("1", "2", "3")
            store.fault = fault
            with pytest.raises(RuntimeError, match="回执" if fault == "receipt" else fault):
                await store.refresh(changed, 2, initial)
            if fault == "ack":
                delivered = await store.verify(2, 2, 3, 3)
            else:
                assert await store.verify(1, 1, 1, 1) == first
            store.fault = ""
            retried = await store.refresh(changed, 2, initial)
            assert await store.refresh(changed, 2, initial) == retried
            committed = await store.verify(2, 2, 3, 3)
            assert first < committed
            if fault == "ack":
                assert committed == delivered

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["same", "stale"])
def test_concurrent_refresh(mode: str) -> None:
    async def run() -> None:
        async with fixture() as store, asyncio.timeout(15):
            prepared, release = asyncio.Event(), asyncio.Event()

            async def pause() -> None:
                prepared.set()
                await release.wait()

            async def contender() -> BiliCheckpoint | None:
                if mode == "same":
                    return await store.refresh(store.parts("1", "2"), 1)
                with pytest.raises(ValueError, match="检查点已变化"):
                    await store.refresh(store.parts("1", "3"), 2)
                return None

            store.before_commit = pause
            async with asyncio.TaskGroup() as group:
                first = group.create_task(store.refresh(store.parts("1", "2"), 1))
                await prepared.wait()
                owner = await store.pid.get()
                second = group.create_task(contender())
                waiting = await store.pid.get()
                assert owner != waiting
                async with store.db.session() as reader:
                    # 以 PostgreSQL 实际锁等待为准，不能用先后启动时间推断。
                    for _ in range(200):
                        if await reader.scalar(
                            text("SELECT :owner = ANY(pg_blocking_pids(:waiting))"),
                            {"owner": owner, "waiting": waiting},
                        ):
                            break
                        await asyncio.sleep(0.01)
                    else:
                        pytest.fail("未观察到两个连接争用同一投稿行")
                await store.verify(0, 0, 0, 0)
                release.set()
            if mode == "same":
                assert first.result() == second.result()
            await store.verify(1, 1, 2, 2)

    asyncio.run(run())


@pytest.mark.parametrize("config", ["fixture", "changed"])
def test_media_reversion(config: str) -> None:
    async def run() -> None:
        async with fixture() as store:
            initial = await store.refresh(store.parts("1"), 1)
            changed = await store.refresh(store.parts("1", media="b"), 2, initial)
            ids = await store.verify(2, 2, 1, 2)
            back = await store.refresh(store.parts("1"), 3, changed, config=config)
            assert initial.units == back.units
            assert ids <= await store.verify(3, 3, 1, 2 if config == "fixture" else 3)
            async with store.db.session_factory.begin() as tx:
                unit = await tx.get(Content, dict(back.units)["1"])
                assert unit
                unit.archived_at = START
            with pytest.raises(ValueError, match="来源受保护"):
                await store.refresh(store.parts("1", media="c"), 4, back)
            await store.verify(3, 3, 1, 2 if config == "fixture" else 3)

    asyncio.run(run())


@pytest.mark.parametrize("case", ["added", "truncated", "stale", "expired", "denied", "limited"])
def test_view_to_checkpoint(case: str) -> None:
    async def run() -> None:
        async with fixture() as store:
            lane, lease = await build(MonitorLimits(2, 50, 60, 0, 5))
            poll = PublicationPoll(store.db, lane)
            target = store.video
            requests: list[BiliVideo] = []

            async def fetch(state: bytes, video: BiliVideo) -> BiliViewObservation:
                requests.append(video)
                assert state == b"fixture"
                assert video == target
                if len(requests) == 1:
                    return observed(video, 1, START + timedelta(minutes=1))
                result = observed(video, 3, START + timedelta(minutes=2))
                if case == "truncated":
                    raw = detail(video, 21)
                    raw["data"]["pages"].pop()
                    return replace(result, payload=raw)
                if case == "stale":
                    lane.sessions.invalidate(lease)
                if case == "expired":
                    return replace(result, payload={"code": -101})
                if case == "denied":
                    raise Unauthorized
                if case == "limited":
                    return replace(result, payload={"code": -412})
                return result

            async def read(video: BiliVideo) -> tuple[BiliManifest, datetime]:
                return await read_bili_view(
                    video,
                    account=store.account,
                    poll=poll,
                    lease=lease,
                    fetch=fetch,
                )

            async def refresh(prior: BiliCheckpoint | None = None) -> BiliCheckpoint:
                return await refresh_bili_video(
                    target,
                    expected_success_at=prior.state.last_success_at if prior else None,
                    store=store,
                    stage_contract="fixture.v1",
                    config_signature="fixture",
                    read_detail=read,
                )

            with pytest.raises(ValueError, match="监听账号"):
                await read(BiliVideo(bvid=target.bvid, owner_mid=target.owner_mid + "1"))
            assert not requests
            initial = await refresh()
            first = await store.verify(1, 1, 1, 1)
            if case == "added":
                next_version = await refresh(initial)
                assert dict(next_version.units)["1"] == dict(initial.units)["1"]
                assert first < await store.verify(2, 2, 3, 3)
                async with store.db.session() as tx:
                    tasks = list(
                        await tx.scalars(
                            select(Task).where(
                                Task.content_id.in_(dict(next_version.units).values()),
                            )
                        )
                    )
                    assert all(t.input_manifest["node_id"] == "RESOLVE_MEDIA" for t in tasks)
                assert requests == [target, target]
                return

            limited_at = None
            if case == "truncated":
                with pytest.raises(ValueError, match="清单不完整"):
                    await refresh(initial)
            elif case == "limited":
                # 合成时钟只用于此用例，保留冷却行，不阻塞同一隔离库后续用例。
                limited_at = datetime.now(UTC) - timedelta(days=1)
                with patch(
                    "finintel.collection.publication_poll.datetime", wraps=datetime
                ) as clock:
                    clock.now.return_value = limited_at
                    with pytest.raises(Limited):
                        await refresh(initial)
                    with pytest.raises(Changed):
                        await refresh(initial)
            else:
                rejection = {"stale": "STALE", "expired": "EXPIRED", "denied": "PERMISSION_DENIED"}
                with pytest.raises(SessionBlocked, match=rejection[case]):
                    await refresh(initial)
                with pytest.raises(SessionBlocked, match="STALE"):
                    await refresh(initial)
            assert requests == [target, target]
            assert await store.verify(1, 1, 1, 1, limited_at=limited_at) == first

    asyncio.run(run())
