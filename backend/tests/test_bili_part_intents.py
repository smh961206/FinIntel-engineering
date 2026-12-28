"""M2-01 用合成清单检验单 P 处理意图，未登记正式任务。"""

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from finintel.collection.bili_part_intents import BiliPartIntent, build_bili_part_intents
from finintel.collection.bili_parts import (
    BiliManifest,
    BiliPart,
    BiliPartDiff,
    BiliVideo,
    observe_bili_parts,
)

VIDEO = BiliVideo(bvid="BV1fixture", owner_mid="42")
SNAPSHOT = UUID(int=100)
UNITS = {(VIDEO.bvid, str(n)): UUID(int=n) for n in range(1, 4)}
SHA = "a" * 64


def _diff(*parts: BiliPart, prior: BiliPartDiff | None = None) -> BiliPartDiff:
    detail = BiliManifest(
        provider="bilibili",
        video=VIDEO,
        kind="VIDEO",
        complete=True,
        part_count=len(parts),
        parts=parts,
    )
    at = (
        prior.state.last_success_at + timedelta(minutes=5)
        if prior
        else datetime(2026, 12, 27, tzinfo=UTC)
    )
    return observe_bili_parts(
        VIDEO, detail, previous=prior.state if prior else None, observed_at=at
    )


def _part(cid: str, position: int = 1, sha: str | None = SHA) -> BiliPart:
    return BiliPart(cid=cid, observed_part_no=position, availability="AVAILABLE", media_sha256=sha)


def _intents(
    diff: BiliPartDiff,
    *,
    snapshot: UUID | None = SNAPSHOT,
    units: Mapping[tuple[str, str], UUID] = UNITS,
    workflow: str = "v1",
    config: str = "offline-1",
) -> tuple[BiliPartIntent, ...]:
    return build_bili_part_intents(
        diff,
        snapshot_id=snapshot,
        manifest_hash=diff.state.manifest.manifest_hash,
        unit_ids=units,
        workflow_version=workflow,
        config_signature=config,
    )


def test_replay_and_new_cid_without_fingerprint() -> None:
    old = _diff(_part("1"))
    new = _diff(_part("2", sha=None), _part("1", 2), _part("3", 3), prior=old)
    intents = _intents(new)
    assert intents == _intents(new)
    assert [(i.cid, i.action) for i in intents] == [("2", "RESOLVE_MEDIA"), ("3", "PREPARE_MEDIA")]
    assert intents[0].media_sha256 is None
    assert intents[1].media_sha256 == SHA
    assert intents[0].unit_id == UNITS[VIDEO.bvid, "2"]
    assert intents[0].fanout_key != intents[1].fanout_key
    replay = _diff(*new.state.manifest.parts, prior=new)
    assert _intents(replay, snapshot=None, units={}) == ()


def test_return_to_known_input_has_new_fanout_but_same_processing_key() -> None:
    old = _diff(_part("1"), _part("2", 2))
    replaced = _diff(_part("1", sha="b" * 64), _part("2", 2), prior=old)
    returned = _diff(
        _part("2"), _part("1", 2).model_copy(update={"title": "新标题"}), prior=replaced
    )
    original, other = _intents(old)
    (changed,) = _intents(replaced, snapshot=UUID(int=101))
    (restored,) = _intents(returned, snapshot=UUID(int=102))
    assert original.input_key != other.input_key
    assert original.input_key != changed.input_key
    assert original.input_key == restored.input_key
    assert len({original.fanout_key, changed.fanout_key, restored.fanout_key}) == 3
    assert restored.trigger == "MEDIA_CHANGED"
    assert original.input_key != _intents(old, workflow="v2")[0].input_key
    assert original.input_key != _intents(old, config="offline-2")[0].input_key


def test_missing_then_returned_with_same_unknown_or_replaced_media() -> None:
    old = _diff(_part("1"), _part("2", 2))
    missing = _diff(_part("1"), prior=old)
    assert _intents(missing) == ()
    assert _intents(_diff(_part("1"), _part("2", 2), prior=missing)) == ()
    assert _intents(_diff(_part("1"), _part("2", 2, None), prior=missing)) == ()
    replaced = _diff(_part("1"), _part("2", 2, "c" * 64), prior=missing)
    (intent,) = _intents(replaced)
    assert (intent.cid, intent.trigger) == ("2", "MEDIA_CHANGED")


def test_missing_or_conflicting_mapping_blocks_whole_batch_until_replay() -> None:
    diff = _diff(_part("1"), _part("2", 2))
    first = {(VIDEO.bvid, "1"): UUID(int=1)}
    for units in (
        first,
        {**first, ("BV2other", "2"): UUID(int=2)},
        {**first, (VIDEO.bvid, "2"): UUID(int=1)},
    ):
        with pytest.raises(ValueError, match="映射"):
            _intents(diff, units=units)
    assert [intent.cid for intent in _intents(diff)] == ["1", "2"]


def test_added_cid_cannot_reuse_an_unchanged_or_absent_units_identity() -> None:
    prior = _diff(_part("1"), _part("2", 2))
    new = _diff(_part("1"), _part("3", 2), prior=prior)
    for previous_cid in ("1", "2"):
        units = {**UNITS, (VIDEO.bvid, "3"): UNITS[VIDEO.bvid, previous_cid]}
        with pytest.raises(ValueError, match="映射"):
            _intents(new, units=units)


def test_incomplete_fanout_cannot_drop_an_addition_or_replacement() -> None:
    old = _diff(_part("1"))
    new = _diff(_part("1", sha="c" * 64), _part("2", 2), prior=old)
    for partial in ((), ("1",), ("2",), ("1", "1", "2")):
        with pytest.raises(ValueError, match="候选"):
            _intents(replace(new, media_candidates=partial))
    assert [intent.cid for intent in _intents(new)] == ["1", "2"]


def test_first_availability_can_resolve_media_but_later_uncertainty_cannot() -> None:
    part = _part("1", sha=None)
    unavailable = _diff(part.model_copy(update={"availability": "UNKNOWN"}))
    assert _intents(unavailable) == ()
    first = _diff(part, prior=unavailable)
    (intent,) = _intents(first)
    assert (intent.trigger, intent.action) == ("RESTORED", "RESOLVE_MEDIA")
    edited = _diff(part.model_copy(update={"title": "题目"}), prior=first)
    pending = _diff(part.model_copy(update={"size_bytes": 256}), prior=edited)
    assert _intents(edited) == ()
    assert _intents(pending) == ()
    for diff in (unavailable, edited, pending):
        with pytest.raises(ValueError, match="候选"):
            _intents(replace(diff, media_candidates=("1",)))


def test_snapshot_and_frozen_contract_are_required_for_processing() -> None:
    first = _diff(_part("1"))
    second = _diff(_part("1"), _part("2", 2), prior=first)
    with pytest.raises(ValueError, match="不匹配"):
        build_bili_part_intents(
            second,
            snapshot_id=SNAPSHOT,
            manifest_hash=first.state.manifest.manifest_hash,
            unit_ids=UNITS,
            workflow_version="v1",
            config_signature="offline-1",
        )
    for snapshot in (None, UUID(int=0)):
        with pytest.raises(ValueError, match="缺少目标快照"):
            _intents(second, snapshot=snapshot)
    with pytest.raises(ValueError, match="工作流版本"):
        _intents(second, workflow=" ")
    with pytest.raises(ValueError, match="配置签名"):
        _intents(second, config="")
