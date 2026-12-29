"""AT-046、AT-047 的合成复查与事务故障注入，不连接平台或数据库。"""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

import pytest

from finintel.collection.bili_part_intents import BiliPartIntent
from finintel.collection.bili_parts import (
    BiliManifest,
    BiliManifestPage,
    BiliPart,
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

VIDEO = BiliVideo(bvid="BV1fixture", owner_mid="101")
START = datetime(2026, 12, 1, tzinfo=UTC)


def manifest(*cids: str, video: BiliVideo = VIDEO, media: str | None = "a") -> BiliManifest:
    return BiliManifest(
        provider="bilibili",
        kind="VIDEO",
        video=video,
        complete=True,
        part_count=len(cids),
        parts=tuple(
            BiliPart(
                cid=cid,
                observed_part_no=i,
                title=f"第{i}段",
                media_sha256=media * 64 if media else None,
                availability="AVAILABLE",
            )
            for i, cid in enumerate(cids, 1)
        ),
    )


@dataclass
class Rows:
    current: BiliCheckpoint | None = None
    units: dict[str, UUID] = field(default_factory=dict)
    archived: set[str] = field(default_factory=set)
    merged: dict[str, UUID] = field(default_factory=dict)
    versions: list[tuple[BiliCheckpoint, tuple[PartChange, ...]]] = field(default_factory=list)
    tasks: dict[BiliMediaInput, UUID] = field(default_factory=dict)
    snapshots: list[UUID] = field(default_factory=list)
    intents: dict[str, BiliPartIntent] = field(default_factory=dict)
    outbox: list[UUID] = field(default_factory=list)


@dataclass
class Transaction:
    video: BiliVideo
    rows: Rows
    step: Callable[[str], None]
    fault: str | None

    @property
    def current(self) -> BiliCheckpoint | None:
        return self.rows.current

    async def unit_bindings(self, cids: frozenset[str]) -> dict[str, BiliUnitBinding]:
        bindings = {}
        for cid in cids:
            uid = self.rows.units.get(cid)
            if cid in self.rows.archived:
                binding = BiliUnitBinding(self.video, cid, uid, "SUPPRESSED")
            elif cid in self.rows.merged:
                binding = BiliUnitBinding(self.video, cid, uid, "MERGED")
            else:
                binding = BiliUnitBinding(self.video, cid, uid, "ACTIVE" if uid else "NEW")
            bindings[cid] = binding
        return bindings

    async def append_version(
        self, snapshot_id: UUID, snapshot: BiliCheckpoint, changes: tuple[PartChange, ...]
    ) -> None:
        for cid, unit_id in snapshot.units:
            self.rows.units.setdefault(cid, unit_id)
        self.rows.snapshots.append(snapshot_id)
        self.rows.versions.append((snapshot, changes))
        self.step("version")

    async def ensure_task(
        self, key: BiliMediaInput, intent: BiliPartIntent
    ) -> BiliTaskReceipt | None:
        assert intent.snapshot_id == self.rows.snapshots[-1]
        assert intent.unit_id == key.unit_id
        assert intent.fanout_key not in self.rows.intents
        self.rows.intents[intent.fanout_key] = intent
        self.step("intent")
        if key in self.rows.tasks:
            return BiliTaskReceipt(self.rows.tasks[key], key)
        task_id = uuid4()
        self.rows.tasks[key] = task_id
        self.step(f"task-{len(self.rows.tasks)}")
        self.rows.outbox.append(task_id)
        self.step(f"outbox-{len(self.rows.outbox)}")
        if self.fault == "missing":
            return None
        if self.fault == "duplicate":
            return BiliTaskReceipt(self.rows.outbox[0], next(iter(self.rows.tasks)))
        if self.fault == "duplicate_id":
            return BiliTaskReceipt(self.rows.outbox[0], key)
        return BiliTaskReceipt(task_id, key)

    async def advance(self, checkpoint: BiliCheckpoint) -> None:
        self.rows.current = checkpoint
        self.step("cursor")


class Store:
    def __init__(self) -> None:
        self.saved: dict[str, Rows] = {}
        self.steps: list[str] = []
        self.fault: str | None = None
        self.locked = False

    def step(self, name: str) -> None:
        self.steps.append(name)
        if name == self.fault:
            raise RuntimeError(name)

    @asynccontextmanager
    async def lock_video(self, target: BiliVideo) -> AsyncIterator[BiliRefreshTransaction]:
        assert not self.locked
        self.locked = True
        try:
            rows = deepcopy(self.saved.get(target.bvid, Rows()))
            yield Transaction(target, rows, self.step, self.fault)
            self.step("commit")
            self.saved[target.bvid] = rows
            self.step("ack")
        finally:
            self.locked = False

    def refresh(
        self,
        detail: BiliDetail,
        minute: int,
        prior: BiliCheckpoint | None = None,
        *,
        target: BiliVideo = VIDEO,
        stage: str = "download.v1",
        config: str = "fixture",
    ) -> BiliCheckpoint:
        async def read(video: BiliVideo) -> tuple[BiliDetail, datetime]:
            assert video == target
            assert not self.locked
            self.step("read")
            return detail, START + timedelta(minutes=minute)

        self.steps.clear()
        return asyncio.run(
            refresh_bili_video(
                target,
                expected_success_at=prior.state.last_success_at if prior else None,
                read_detail=read,
                store=self,
                stage_contract=stage,
                config_signature=config,
            )
        )


def test_known_bv_rechecks_keep_old_order_and_only_register_new_units() -> None:
    db = Store()
    first = db.refresh(manifest("1"), 0)
    two = db.refresh(manifest("1", "2"), 1, first)
    three = db.refresh(manifest("1", "2", "3"), 2, two)
    assert db.steps == [
        "read",
        "version",
        "intent",
        "task-3",
        "outbox-3",
        "cursor",
        "commit",
        "ack",
    ]
    reordered = db.refresh(manifest("3", "2", "1"), 3, three)
    absent = db.refresh(manifest("3", "1"), 4, reordered)
    restored = db.refresh(manifest("1", "2", "3"), 5, absent)
    fresh = db.refresh(manifest("1", "2", "3"), 6, restored)
    assert db.steps == ["read", "cursor", "commit", "ack"]
    assert fresh.state.last_success_at == START + timedelta(minutes=6)
    assert fresh.units == restored.units == absent.units == reordered.units == three.units
    assert three.units[:2] == two.units
    assert two.units[:1] == first.units
    rows = db.saved[VIDEO.bvid]
    assert len(rows.versions) == 6
    assert rows.versions[2][0] == three
    assert rows.versions[3][1][0] == PartChange("3", ("TITLE_CHANGED", "REORDERED"))
    assert [key.unit_id for key in rows.tasks] == list(dict(three.units).values())
    assert rows.outbox == list(rows.tasks.values())


@pytest.mark.parametrize(
    "fault",
    ["read", "version", "intent", "task-2", "outbox-3", "cursor", "commit", "missing", "duplicate"],
)
def test_failed_batch_never_skips_a_task_or_advances_and_can_resume(fault: str) -> None:
    db = Store()
    first = db.refresh(manifest("1"), 0)
    before = deepcopy(db.saved)
    db.fault = fault
    detail = manifest("1", "2", "3")
    with pytest.raises(RuntimeError, match="回执" if fault in ("missing", "duplicate") else fault):
        db.refresh(detail, 1, first)
    assert db.saved == before
    if fault not in ("cursor", "commit"):
        assert "cursor" not in db.steps
    if fault in ("task-2", "missing"):
        assert "task-3" not in db.steps

    restarted = Store()
    restarted.saved = deepcopy(db.saved)
    resumed = restarted.refresh(detail, 2, first)
    rows = restarted.saved[VIDEO.bvid]
    assert rows.current == resumed
    assert len(rows.versions) == 2
    assert len(rows.tasks) == len(set(rows.outbox)) == 3
    assert first.units == resumed.units[:1]


def test_lost_commit_ack_and_late_response_do_not_republish() -> None:
    db = Store()
    first = db.refresh(manifest("1"), 0)
    db.fault = "ack"
    with pytest.raises(RuntimeError, match="ack"):
        db.refresh(manifest("1", "2"), 1, first)
    committed = deepcopy(db.saved)
    db.fault = None
    assert db.refresh(manifest("1", "2"), 1, first) == committed[VIDEO.bvid].current
    assert db.steps == ["read", "commit", "ack"]
    with pytest.raises(ValueError, match="检查点"):
        db.refresh(manifest("1", "3"), 2, first)
    assert db.saved == committed


def test_old_receipt_for_only_one_new_cid_must_not_advance() -> None:
    db = Store()
    first = db.refresh(manifest("1"), 0)
    before = deepcopy(db.saved)
    db.fault = "duplicate"
    with pytest.raises(RuntimeError, match="回执"):
        db.refresh(manifest("1", "2"), 1, first)
    assert db.saved == before
    assert "cursor" not in db.steps


def test_same_task_id_for_two_different_inputs_cannot_satisfy_both() -> None:
    db = Store()
    db.fault = "duplicate_id"
    with pytest.raises(RuntimeError, match="回执"):
        db.refresh(manifest("1", "2"), 0)
    assert db.saved == {}
    assert "cursor" not in db.steps


def test_same_cid_in_other_container_is_independent_and_owner_mismatch_is_rejected() -> None:
    db = Store()
    first = db.refresh(manifest("1"), 0)
    other = BiliVideo(bvid="BVother", owner_mid=VIDEO.owner_mid)
    second = db.refresh(manifest("1", video=other), 0, target=other)
    assert first.units != second.units
    before = deepcopy(db.saved)
    wrong = BiliVideo(bvid=VIDEO.bvid, owner_mid="999")
    for target, detail in (
        (VIDEO, manifest("1", video=wrong)),
        (VIDEO, manifest("1", video=other)),
        (wrong, manifest("1", video=wrong)),
        (VIDEO, manifest("1", "2").model_copy(update={"part_count": 3})),
        (VIDEO, manifest("1", "2").model_copy(update={"complete": False})),
    ):
        with pytest.raises(ValueError, match=r"复查目标|不完整"):
            db.refresh(detail, 1, first, target=target)
        assert db.saved == before
        assert db.steps == ["read"]


@pytest.mark.parametrize(
    ("stage", "config", "expected"),
    [("download.v1", "fixture", 2), ("download.v2", "fixture", 3), ("download.v1", "other", 3)],
)
def test_return_to_previously_seen_media_reuses_only_identical_task_input(
    stage: str, config: str, expected: int
) -> None:
    db = Store()
    first = db.refresh(manifest("1"), 0)
    changed = db.refresh(manifest("1", media="b"), 1, first)
    restored = db.refresh(manifest("1"), 2, changed, stage=stage, config=config)
    rows = db.saved[VIDEO.bvid]
    assert len(rows.versions) == 3
    assert restored.units == first.units
    assert len(rows.tasks) == len(rows.outbox) == expected
    assert {k.media_sha256 for k in rows.tasks} == {"a" * 64, "b" * 64}
    assert BiliMediaInput(first.units[0][1], "a" * 64, stage, config) in rows.tasks


def test_known_bv_missing_previous_checkpoint_never_turns_into_an_initial_import() -> None:
    db = Store()
    prior = Store().refresh(manifest("1"), 0)
    with pytest.raises(ValueError, match="检查点"):
        db.refresh(manifest("1", "2"), 1, prior)
    assert db.saved == {}
    assert db.steps == ["read"]


def test_missing_or_aliased_identity_after_absence_is_rejected() -> None:
    db = Store()
    prior = db.refresh(manifest("1", "2"), 0)
    absent = db.refresh(manifest("1"), 1, prior)
    one, two = absent.units
    for identities in ((one,), (one, ("2", one[1])), (one, two, two), (one, ("2", UUID(int=0)))):
        with pytest.raises(ValueError, match="映射"):
            BiliCheckpoint(absent.state, identities)


@pytest.mark.parametrize("protection", ["archived", "merged"])
@pytest.mark.parametrize("previously_seen", [False, True])
def test_protected_cid_cannot_be_recreated_or_revived(
    protection: str, previously_seen: bool
) -> None:
    db = Store()
    prior = db.refresh(manifest("1", "2") if previously_seen else manifest("1"), 0)
    absent = db.refresh(manifest("1"), 1, prior)
    rows = db.saved[VIDEO.bvid]
    if protection == "archived":
        rows.archived.add("2")
    else:
        rows.merged["2"] = uuid4()
    before = deepcopy(db.saved)
    with pytest.raises(ValueError, match="来源"):
        db.refresh(manifest("1", "3", "2", media="b"), 2, absent)
    assert db.saved == before
    assert db.steps == ["read"]


def test_swapped_cid_bindings_reject_reorder_before_writing_either_unit() -> None:
    db = Store()
    prior = db.refresh(manifest("1", "2"), 0)
    units = db.saved[VIDEO.bvid].units
    units["1"], units["2"] = units["2"], units["1"]
    before = deepcopy(db.saved)
    with pytest.raises(ValueError, match="来源"):
        db.refresh(manifest("2", "1"), 1, prior)
    assert db.saved == before
    assert db.steps == ["read"]


def test_partial_or_mixed_pages_do_not_publish_or_hide_later_cids() -> None:
    db = Store()
    full = manifest(*(str(n) for n in range(1, 24)))
    old = db.refresh(manifest(*(str(n) for n in range(1, 23))), 0)
    first = BiliManifestPage(
        provider="bilibili",
        kind="VIDEO",
        video=VIDEO,
        declared_total=23,
        has_more=True,
        parts=full.parts[:20],
        source_revision="r2",
    )
    last = first.model_copy(update={"parts": full.parts[20:], "has_more": False})
    other = BiliVideo(bvid="BVother", owner_mid=VIDEO.owner_mid)
    wrong_owner = BiliVideo(bvid=VIDEO.bvid, owner_mid="999")
    duplicate = last.parts[0].model_copy(update={"cid": "1"})
    before = deepcopy(db.saved)
    invalid: tuple[tuple[BiliManifestPage, ...], ...] = (
        (),
        (first,),
        (first.model_copy(update={"declared_total": 20}),),
        (first.model_copy(update={"has_more": False}),),
        (first.model_copy(update={"has_more": False}), last),
        (first, last.model_copy(update={"declared_total": 22})),
        (first, last.model_copy(update={"video": other})),
        (first, last.model_copy(update={"video": wrong_owner})),
        (first, last.model_copy(update={"source_revision": "r3"})),
        (
            first.model_copy(update={"source_revision": None}),
            last.model_copy(update={"source_revision": None}),
        ),
        (first, last.model_copy(update={"parts": (duplicate, *last.parts[1:])})),
        (first, last.model_copy(update={"parts": tuple(reversed(last.parts))})),
        (first, first, last),
        (first, last.model_copy(update={"parts": last.parts[1:]})),
    )
    for pages in invalid:
        with pytest.raises(ValueError, match="分 P"):
            db.refresh(pages, 1, old)
        assert db.saved == before
        assert db.steps == ["read"]
    recovered = db.refresh((first, last), 2, old)
    assert recovered.state.manifest == full
    assert recovered.units[:22] == old.units
    assert db.steps == [
        "read",
        "version",
        "intent",
        "task-23",
        "outbox-23",
        "cursor",
        "commit",
        "ack",
    ]


def test_confirmed_twenty_is_not_a_magic_truncation_threshold() -> None:
    db = Store()
    full = manifest(*(str(n) for n in range(1, 23)))
    old = db.refresh(full, 0)
    confirmed = BiliManifestPage(
        provider="bilibili",
        kind="VIDEO",
        video=VIDEO,
        declared_total=20,
        has_more=False,
        parts=full.parts[:20],
    )
    shorter = db.refresh((confirmed,), 1, old)
    assert shorter.units == old.units
    assert shorter.state.manifest.part_count == 20
    assert db.saved[VIDEO.bvid].versions[-1][1] == (
        PartChange("21", ("UNAVAILABLE",)),
        PartChange("22", ("UNAVAILABLE",)),
    )
    restored = db.refresh(full, 2, shorter)
    assert restored.units == old.units
    assert len(db.saved[VIDEO.bvid].outbox) == 22


@pytest.mark.parametrize("new_part", [False, True])
def test_swapped_unchanged_units_also_block_refresh(new_part: bool) -> None:
    db = Store()
    prior = db.refresh(manifest("1", "2"), 0)
    units = db.saved[VIDEO.bvid].units
    units["1"], units["2"] = units["2"], units["1"]
    before = deepcopy(db.saved)
    with pytest.raises(ValueError, match="来源"):
        db.refresh(manifest("1", "2", "3") if new_part else manifest("1", "2"), 1, prior)
    assert db.saved == before
    assert db.steps == ["read"]


def test_unchanged_archived_sibling_is_not_reactivated_by_a_new_part() -> None:
    db = Store()
    prior = db.refresh(manifest("1"), 0)
    db.saved[VIDEO.bvid].archived.add("1")
    updated = db.refresh(manifest("1", "2"), 1, prior)
    rows = db.saved[VIDEO.bvid]
    assert rows.archived == {"1"}
    assert updated.units[:1] == prior.units
    assert [key.unit_id for key in rows.tasks] == list(dict(updated.units).values())


def test_identical_audio_does_not_hide_new_chart_or_new_part() -> None:
    audio = b"fixture-same-audio"
    old_hash = sha256(audio + b"chart:1").hexdigest()
    new_hash = sha256(audio + b"chart:2").hexdigest()
    original = manifest("1")
    first_part = original.parts[0].model_copy(update={"media_sha256": old_hash})
    db = Store()
    prior = db.refresh(original.model_copy(update={"parts": (first_part,)}), 0)
    updated = manifest("1", "2")
    parts = tuple(p.model_copy(update={"media_sha256": new_hash}) for p in updated.parts)
    current = db.refresh(updated.model_copy(update={"parts": parts}), 1, prior)
    tasks = db.saved[VIDEO.bvid].tasks
    assert prior.units == current.units[:1]
    assert [(key.unit_id, key.media_sha256) for key in tasks] == [
        (prior.units[0][1], old_hash),
        (prior.units[0][1], new_hash),
        (current.units[1][1], new_hash),
    ]


def test_snapshot_intents_and_task_receipts_survive_replay_and_media_reversion() -> None:
    db = Store()
    first = db.refresh(manifest("1", media="a"), 0)
    second = db.refresh(manifest("1", media="b"), 1, first)
    third = db.refresh(manifest("1", media="a"), 2, second)
    assert db.refresh(manifest("1", media="a"), 2, second) == third
    rows = db.saved[VIDEO.bvid]
    a, b, again = rows.intents.values()
    assert len(rows.snapshots) == len(rows.intents) == 3
    assert a.input_key == again.input_key != b.input_key
    assert len(rows.tasks) == len(rows.outbox) == 2
