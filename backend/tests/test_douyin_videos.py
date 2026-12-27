"""抖音视频的合成详情，独立来源与同事务检查点。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

import pytest

from finintel.collection.douyin_videos import (
    DouyinBinding,
    DouyinCheckpoint,
    DouyinTransaction,
    DouyinVideo,
    commit_douyin_videos,
)
from finintel.collection.video_tasks import VideoMediaInput, VideoTaskReceipt

START = datetime(2026, 12, 1, tzinfo=UTC)
OWNER = "fixture-owner"
AUDIO = b"fixture-same-audio"


def video(aweme_id: str, chart: bytes = b"chart:1") -> DouyinVideo:
    return DouyinVideo(
        provider="douyin",
        kind="VIDEO",
        aweme_id=aweme_id,
        owner_sec_uid=OWNER,
        media_sha256=sha256(AUDIO + chart).hexdigest(),
        metadata_sha256="a" * 64,
    )


@dataclass
class Rows:
    current: DouyinCheckpoint | None = None
    sources: dict[str, DouyinBinding] = field(default_factory=dict)
    versions: list[DouyinVideo] = field(default_factory=list)
    tasks: dict[VideoMediaInput, UUID] = field(default_factory=dict)
    outbox: list[UUID] = field(default_factory=list)
    fault: str | None = None

    async def bindings(self, ids: frozenset[str]) -> dict[str, DouyinBinding]:
        return {key: self.sources.get(key, DouyinBinding("NEW", None, None)) for key in ids}

    async def append_version(self, unit_id: UUID, item: DouyinVideo) -> None:
        self.sources[item.aweme_id] = DouyinBinding("ACTIVE", unit_id, item)
        self.versions.append(item)

    async def ensure_task(self, key: VideoMediaInput) -> VideoTaskReceipt | None:
        if key not in self.tasks:
            self.tasks[key] = uuid4()
            if len(self.tasks) == 3:
                if self.fault == "outbox":
                    raise RuntimeError("outbox")
                if self.fault == "missing":
                    return None
                if self.fault == "stale":
                    key = next(iter(self.tasks))
                if self.fault == "duplicate":
                    return VideoTaskReceipt(self.outbox[-1], key)
            self.outbox.append(self.tasks[key])
        return VideoTaskReceipt(self.tasks[key], key)

    async def advance(self, checkpoint: DouyinCheckpoint) -> None:
        self.current = checkpoint
        if self.fault == "cursor":
            raise RuntimeError("cursor")


class Store:
    def __init__(self) -> None:
        self.saved = Rows()

    @asynccontextmanager
    async def lock_videos(self, owner_sec_uid: str) -> AsyncIterator[DouyinTransaction]:
        assert owner_sec_uid == OWNER
        rows = deepcopy(self.saved)
        yield rows
        self.saved = rows

    def commit(
        self,
        ids: str,
        *items: DouyinVideo,
        minute: int = 1,
        previous: DouyinCheckpoint | None = None,
    ) -> DouyinCheckpoint:
        return asyncio.run(
            commit_douyin_videos(
                self,
                owner_sec_uid=OWNER,
                expected_ids=frozenset(ids.split()),
                videos=items,
                observed_at=START + timedelta(minutes=minute),
                previous=previous,
                stage_contract="download.v1",
                config_signature="fixture",
            )
        )


def test_same_audio_changed_chart_and_independent_upload_each_get_a_task() -> None:
    store = Store()
    a, b = video("1"), video("2", b"chart:2")
    changed = video("1", b"chart:2")
    first = store.commit("1", a)
    original = store.saved.sources["1"].unit_id
    second = store.commit("1 2", changed, b, b, minute=2, previous=first)
    assert store.saved.sources["1"].unit_id == original
    assert store.saved.sources["2"].unit_id != original
    assert store.saved.versions == [a, changed, b]
    assert [(key.unit_id, key.media_sha256) for key in store.saved.tasks] == [
        (original, a.media_sha256),
        (original, changed.media_sha256),
        (store.saved.sources["2"].unit_id, b.media_sha256),
    ]
    assert store.commit("1 2", b, changed, minute=2, previous=first) == second
    updated = changed.model_copy(update={"metadata_sha256": "b" * 64})
    third = store.commit("1 2", b, updated, minute=3, previous=second)
    assert store.saved.versions == [a, changed, b, updated]
    store.commit("1", a, minute=4, previous=third)
    assert len(store.saved.outbox) == len(store.saved.tasks) == 3
    with pytest.raises(ValueError, match="检查点"):
        store.commit("1", changed, minute=5, previous=first)


@pytest.mark.parametrize("fault", ["outbox", "missing", "duplicate", "stale", "cursor"])
def test_interrupted_or_misdirected_second_task_blocks_entire_batch(fault: str) -> None:
    store = Store()
    first = store.commit("1", video("1"))
    store.saved.fault = fault
    before = deepcopy(store.saved)
    items = video("1", b"chart:2"), video("2")
    with pytest.raises(RuntimeError, match=r"回执|outbox|cursor"):
        store.commit("1 2", *items, minute=2, previous=first)
    assert store.saved == before
    store.saved.fault = None
    store.commit("1 2", *items, minute=2, previous=first)
    assert len(store.saved.versions) == len(set(store.saved.outbox)) == 3


def test_incomplete_wrong_owner_conflict_and_audio_only_are_not_success() -> None:
    store = Store()
    first = store.commit("1", video("1"))
    original = deepcopy(store.saved)
    two = video("2")
    for items in (
        (video("1"),),
        (video("1"), video("3")),
        (video("1"), two, video("2", b"chart:2")),
        (video("1"), two.model_copy(update={"owner_sec_uid": "other"})),
        (video("1"), two.model_copy(update={"kind": "OPUS"})),
        (
            video("1"),
            two.model_copy(
                update={"media_sha256": None, "audio_sha256": sha256(AUDIO).hexdigest()}
            ),
        ),
    ):
        with pytest.raises(ValueError, match=r"批次|作者|validation error"):
            store.commit("1 2", *items, minute=2, previous=first)
        assert store.saved == original


def test_protected_swapped_or_aliased_units_cannot_be_replaced() -> None:
    store = Store()
    first = store.commit("1 2", video("1"), video("2"))
    old = store.saved.sources["1"]
    for bad in (
        DouyinBinding("SUPPRESSED", old.unit_id, old.current),
        DouyinBinding("MERGED", old.unit_id, old.current),
        DouyinBinding("UNKNOWN", None, None),
        DouyinBinding("ACTIVE", old.unit_id, video("2")),
        DouyinBinding("ACTIVE", store.saved.sources["2"].unit_id, video("1")),
    ):
        store.saved.sources["1"] = bad
        original = deepcopy(store.saved)
        with pytest.raises(ValueError, match=r"来源|共享"):
            store.commit("1 2", video("1", b"chart:2"), video("2"), minute=2, previous=first)
        assert store.saved == original
