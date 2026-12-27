"""M2-01 仅用归一化的合成详情检验 AT-046、AT-047 的差异规则。"""

from datetime import UTC, datetime, timedelta
from typing import Literal

import pytest
from pydantic import ValidationError

from finintel.collection.bili_parts import (
    BiliManifest,
    BiliPart,
    BiliPartDiff,
    BiliPartState,
    BiliVideo,
    PartChange,
    observe_bili_parts,
)

VIDEO = BiliVideo(bvid="BV1fixture", owner_mid="101")
START = datetime(2026, 12, 1, tzinfo=UTC)
ORIGINAL = "a" * 64
REPLACEMENT = "b" * 64


def _part(
    cid: str,
    position: int = 1,
    *,
    title: str | None = None,
    media: str | None = ORIGINAL,
    duration: int | None = None,
    size: int | None = None,
    availability: Literal["AVAILABLE", "UNAVAILABLE", "UNKNOWN"] = "AVAILABLE",
) -> BiliPart:
    return BiliPart(
        cid=cid,
        observed_part_no=position,
        title=title,
        media_sha256=media,
        duration_ms=duration,
        size_bytes=size,
        availability=availability,
    )


def _manifest(*parts: BiliPart, video: BiliVideo = VIDEO) -> BiliManifest:
    return BiliManifest(
        provider="bilibili",
        kind="VIDEO",
        video=video,
        complete=True,
        part_count=len(parts),
        parts=parts,
    )


def _observe(*parts: BiliPart, previous: BiliPartState | None = None) -> BiliPartDiff:
    when = START if previous is None else previous.last_success_at + timedelta(minutes=5)
    return observe_bili_parts(VIDEO, _manifest(*parts), previous=previous, observed_at=when)


def test_known_bv_rechecks_only_add_new_cids_without_a_new_listing() -> None:
    one, two, three = _part("1"), _part("2", 2), _part("3", 3)
    first = _observe(one)
    assert first.changes == (PartChange("1", ("ADDED",)),)
    assert first.media_candidates == ("1",)
    second = _observe(one, two, previous=first.state)
    assert second.media_candidates == ("2",)
    third = _observe(one, two, three, previous=second.state)
    assert third.changes == (PartChange("3", ("ADDED",)),)
    assert third.media_candidates == ("3",)
    assert third.state.manifest.video == first.state.manifest.video
    assert first.state.manifest.parts == (one,)
    assert _observe(one, two, three, previous=second.state) == third


def test_equivalent_detail_only_updates_freshness_and_exact_replay_is_idle() -> None:
    first = _observe(_part("1", title="  "), _part("2", 2, title=" 开场 ")).state
    repeat = _observe(_part("1"), _part("2", 2, title="开场"), previous=first)
    assert repeat.state.last_success_at > first.last_success_at
    assert repeat.state.manifest is first.manifest
    assert repeat.state.history == first.history
    assert repeat.changes == ()
    assert repeat.media_candidates == ()
    replay = observe_bili_parts(VIDEO, first.manifest, previous=first, observed_at=START)
    assert replay == BiliPartDiff(first, (), ())
    with pytest.raises(ValidationError, match="frozen"):
        first.manifest.parts[0].title = "改写历史"  # type: ignore[misc]  # 验证运行时冻结


def test_titles_and_positions_are_not_identity_or_media_inputs() -> None:
    old = _observe(_part("1"), _part("2", 2, title="旧")).state
    new = _observe(_part("2", title="新"), _part("1", 2), previous=old)
    assert new.changes == (
        PartChange("2", ("TITLE_CHANGED", "REORDERED")),
        PartChange("1", ("REORDERED",)),
    )
    assert new.media_candidates == ()
    assert old.manifest.manifest_hash != new.state.manifest.manifest_hash
    assert old.manifest.parts[1].cid == new.state.manifest.parts[0].cid == "2"
    assert old.manifest.parts[1].title == "旧"
    assert old.manifest.parts[1].observed_part_no == 2


def test_cid_replacement_at_same_position_and_return_after_multiple_absences() -> None:
    first = _observe(_part("1"), _part("2", 2)).state
    swapped = _observe(_part("1"), _part("3", 2), previous=first)
    assert swapped.changes == (PartChange("3", ("ADDED",)), PartChange("2", ("UNAVAILABLE",)))
    assert swapped.media_candidates == ("3",)
    later = _observe(_part("1", title="修改"), _part("3", 2), previous=swapped.state)
    assert later.changes == (PartChange("1", ("TITLE_CHANGED",)),)
    restored = _observe(_part("1"), _part("3", 2), _part("2", 3), previous=later.state)
    assert restored.changes[-1] == PartChange("2", ("RESTORED",))
    assert restored.media_candidates == ()
    assert len(restored.state.history) == 3


def test_return_with_verified_replacement_only_affects_that_cid() -> None:
    first = _observe(_part("1"), _part("2", 2)).state
    absent = _observe(_part("1"), previous=first).state
    restored = _observe(_part("1"), _part("2", 2, media=REPLACEMENT), previous=absent)
    assert restored.changes == (PartChange("2", ("RESTORED", "MEDIA_CHANGED")),)
    assert restored.media_candidates == ("2",)
    assert first.manifest.parts[1].media_sha256 == ORIGINAL
    assert _observe(*restored.state.manifest.parts, previous=restored.state).media_candidates == ()


def test_weak_hints_keep_last_verified_media_until_rechecked() -> None:
    first = _observe(_part("1", duration=80)).state
    weak = _observe(_part("1", duration=88, media=None), previous=first)
    assert weak.changes == (PartChange("1", ("UNVERIFIED_MEDIA_CHANGE",)),)
    assert weak.media_candidates == ()
    assert weak.state.history[0].verification_pending
    assert weak.state.history[0].reference == first.manifest.parts[0]
    again = _observe(_part("1", size=100, media=None), previous=weak.state)
    assert again.media_candidates == ()
    assert again.state.history == weak.state.history
    same = _observe(_part("1", size=100), previous=again.state)
    assert same.media_candidates == ()
    assert not same.state.history[0].verification_pending
    changed = _observe(_part("1", media=REPLACEMENT), previous=again.state)
    assert changed.changes == (PartChange("1", ("MEDIA_CHANGED",)),)
    assert changed.media_candidates == ("1",)


@pytest.mark.parametrize("availability", ["UNKNOWN", "UNAVAILABLE"])
def test_unavailable_units_only_become_candidates_when_first_available(
    availability: Literal["UNKNOWN", "UNAVAILABLE"],
) -> None:
    blocked = _part("1", availability=availability)
    first = _observe(blocked)
    assert first.media_candidates == ()
    available = _observe(_part("1"), previous=first.state)
    assert available.media_candidates == ("1",)
    lost = _observe(blocked, previous=available.state)
    assert lost.media_candidates == ()
    assert lost.changes == (PartChange("1", (availability,)),)
    assert _observe(_part("1"), previous=lost.state).media_candidates == ()


def test_response_truncated_to_twenty_parts_cannot_hide_later_parts() -> None:
    parts = tuple(_part(str(i), i) for i in range(1, 23))
    first = _observe(*parts).state
    truncated = first.manifest.model_copy(update={"parts": parts[:20]})
    with pytest.raises(ValidationError, match="不完整"):
        observe_bili_parts(VIDEO, truncated, previous=first, observed_at=START + timedelta(hours=1))
    assert first.last_success_at == START
    assert first.manifest.parts == parts
    assert _observe(*parts, _part("23", 23), previous=first).media_candidates == ("23",)


@pytest.mark.parametrize(
    "patch",
    [
        {"complete": False},
        {"complete": 1},
        {"parts": (), "part_count": 0},
        {"part_count": 1},
        {"part_count": True},
        {"parts": (_part("1"), _part("1", 2))},
        {"parts": (_part("1"), _part("2"))},
        {"parts": (_part("1", 2), _part("2"))},
        {"parts": (_part("1"), _part("2", 3))},
        {"provider": "douyin"},
        {"kind": "OPUS"},
        {"video": BiliVideo(bvid="BV2other", owner_mid="101")},
        {"video": BiliVideo(bvid=VIDEO.bvid, owner_mid="102")},
    ],
)
def test_invalid_or_misdirected_recheck_never_publishes(patch: dict[str, object]) -> None:
    old = _observe(_part("1"), _part("2", 2)).state
    invalid = old.manifest.model_copy(update=patch)
    with pytest.raises(ValueError, match=r"分 P|复查目标|validation error"):
        observe_bili_parts(VIDEO, invalid, previous=old, observed_at=START + timedelta(minutes=1))
    assert old.last_success_at == START
    assert _observe(*old.manifest.parts, previous=old).changes == ()


@pytest.mark.parametrize(
    "patch",
    [
        {"cid": None},
        {"cid": ""},
        {"cid": " "},
        {"cid": "0"},
        {"cid": "01"},
        {"cid": "None"},
        {"cid": True},
        {"observed_part_no": True},
        {"observed_part_no": 0},
        {"duration_ms": -1},
        {"size_bytes": -1},
        {"availability": None},
        {"availability": "DELETED"},
        {"title": "坏\x00标题"},
        {"media_sha256": "https://invalid.example/signed"},
        {"media_url": "not-allowed"},
    ],
)
def test_invalid_part_rejects_whole_detail(patch: dict[str, object]) -> None:
    data = _part("2", 2).model_dump()
    with pytest.raises(ValidationError):
        _manifest(_part("1"), BiliPart.model_validate({**data, **patch}))


def test_delayed_observation_and_previous_state_from_another_bv_are_rejected() -> None:
    old = _observe(_part("1")).state
    new = _manifest(_part("2"))
    for when in (START, START - timedelta(seconds=1), START.replace(tzinfo=None)):
        with pytest.raises(ValueError, match=r"冲突|过期|时区"):
            observe_bili_parts(VIDEO, new, previous=old, observed_at=when)
    other = BiliVideo(bvid="BV2other", owner_mid=VIDEO.owner_mid)
    other_detail = _manifest(_part("1"), video=other)
    with pytest.raises(ValueError, match="复查目标"):
        observe_bili_parts(other, other_detail, previous=old, observed_at=START)
    assert other_detail.manifest_hash != old.manifest.manifest_hash
