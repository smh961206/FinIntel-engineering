"""仅合成数据。期望路径和请求方式独立于被测路由表。"""

from dataclasses import replace

import pytest
from finintel_poc03.models import LiveState, PublicationKind
from finintel_poc03.poll_comparison import Probe, Schedule, Slot
from finintel_poc03.poll_replay import (
    INIT,
    PLAY,
    POST,
    REFLOW,
    STATUS,
    Mode,
    Replay,
    Reply,
    Request,
    Target,
)

T = Target("fixture", "13", "sec", "42")
ONLINE = {"user_id": "13", "live_status": 1, "room_id": "88"}
ROOM = {"id": "88", "status": 2, "owner": {"sec_uid": "sec", "web_rid": "99"}}
VIDEO = {"author": {"sec_uid": "sec"}, "aweme_id": "10", "video": {"duration": 12}}
IMAGE = {"author": {"sec_uid": "sec"}, "aweme_id": "11", "images": [{}]}
ARTICLE = {"author": {"sec_uid": "sec"}, "aweme_id": "12", "article_info": {"title": "合成"}}


def begin(probe: Probe, group: str) -> tuple[Schedule, Slot]:
    plan = Schedule(1)
    for i in range("ABC".index(group)):
        skip = plan.start(probe, T.account, i * probe.interval)
        assert skip
        plan.finish(skip, skip.second)
    slot = plan.start(probe, T.account, "ABC".index(group) * probe.interval)
    assert slot and slot.group == group
    return plan, slot


@pytest.mark.parametrize(("group", "path"), [("A", PLAY), ("B", INIT)])
@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("live_status", 1, "LIVE"),
        ("live_status", 2, "OFFLINE"),
        ("live_status", 0, "OFFLINE"),
        ("live_status", True, "UNKNOWN"),
        ("live_status", 3, "UNKNOWN"),
        ("room_id", "3", "UNKNOWN"),
        ("uid", "7", "UNKNOWN"),
        ("is_locked", True, "UNKNOWN"),
        ("is_hidden", None, "UNKNOWN"),
        ("encrypted", True, "UNKNOWN"),
    ],
)
def test_bili(group: str, path: str, field: str, value: object, expected: str) -> None:
    plan, slot = begin(Probe.BILI, group)
    data: dict[str, object] = {
        "uid": 13,
        "room_id": 42,
        "is_hidden": False,
        "is_locked": False,
        "encrypted": False,
        "live_status": 1,
    }
    data[field] = value
    replay = Replay([Reply(Request("request", path, T), {"code": 0, "data": data})])
    out = replay.run(plan, slot, T, end=slot.second + 1)
    assert out.live == expected and (out.failure is None) == (expected != "UNKNOWN")
    assert len(replay.calls) == 1 and not plan.paused


def status(mode: Mode, items: list[object]) -> Reply:
    return Reply(Request(mode, STATUS, T), {"status_code": 0, "data": [{"user_live": items}]})


@pytest.mark.parametrize(("group", "mode"), [("A", "goto"), ("B", "request")])
@pytest.mark.parametrize(
    ("items", "expected"),
    [
        ([], "OFFLINE"),
        ([{"user_id": "13", "live_status": 0}], "OFFLINE"),
        ([ONLINE], "LIVE"),
        ([ONLINE, ONLINE], "UNKNOWN"),
        ([{}], "UNKNOWN"),
        ([{"user_id": "13", "live_status": 1}], "UNKNOWN"),
        ([dict(ONLINE, user_id_str="23")], "UNKNOWN"),
        ([dict(ONLINE, live_status=True)], "UNKNOWN"),
    ],
)
def test_status(group: str, mode: Mode, items: list[object], expected: str) -> None:
    plan, slot = begin(Probe.LIVE, group)
    replay = Replay(
        [
            status(mode, items),
            Reply(
                Request(mode, REFLOW, T, provider_room_id="88"),
                {"status_code": 0, "data": {"room": ROOM}},
            ),
        ]
    )
    out = replay.run(plan, slot, T, end=slot.second + 1, resolve=True)
    assert out.live == expected
    assert out.binding == ("99" if expected == "LIVE" else None)
    assert len(replay.calls) == (2 if expected == "LIVE" else 1)


@pytest.mark.parametrize(
    "bad",
    [
        dict(ROOM, id=89),
        dict(ROOM, status=4),
        dict(ROOM, owner={"sec_uid": "other", "web_rid": "99"}),
        dict(ROOM, id_str="3"),
    ],
)
def test_bad_reflow(bad: dict[str, object]) -> None:
    plan, slot = begin(Probe.LIVE, "A")
    replay = Replay(
        [
            status("goto", [ONLINE]),
            Reply(
                Request("goto", REFLOW, T, provider_room_id="88"),
                {"status_code": 0, "data": {"room": bad}},
            ),
        ]
    )
    out = replay.run(plan, slot, T, end=1, resolve=True)
    assert out.failure and out.binding is None and out.live == LiveState.UNKNOWN


def listing(mode: Mode, items: list[object], cursor: str | None = None, more: int = 0) -> Reply:
    return Reply(
        Request(mode, POST, T, cursor),
        {"status_code": 0, "has_more": more, "max_cursor": 21, "aweme_list": items},
    )


@pytest.mark.parametrize(("group", "mode"), [("A", "page"), ("B", "lean_page"), ("C", "request")])
def test_posts(group: str, mode: Mode) -> None:
    plan, slot = begin(Probe.POSTS, group)
    replay = Replay([listing(mode, [VIDEO, IMAGE], more=1), listing(mode, [IMAGE, ARTICLE], "21")])
    result = replay.run(plan, slot, T, end=slot.second + 1)
    assert result.additions == frozenset(
        {
            ("10", PublicationKind.VIDEO),
            ("11", PublicationKind.IMAGE_TEXT),
            ("12", PublicationKind.ARTICLE),
        }
    )
    plan, slot = begin(Probe.POSTS, group)
    short = Replay([replace(listing(mode, [VIDEO], more=1), covered=True)])
    assert (
        short.run(plan, slot, T, end=slot.second + 1, known=frozenset({"10"})).additions
        == frozenset()
    )


@pytest.mark.parametrize(
    "tail",
    [
        listing("page", [VIDEO], "21", 1),
        listing("page", [dict(IMAGE, author={"sec_uid": "other"})], "21"),
        listing("page", [dict(IMAGE, aweme_id="10")], "21"),
        listing("page", [], "21", 1),
        listing("page", [IMAGE], "999"),
        listing("request", [IMAGE], "21"),
        replace(listing("page", [IMAGE], "21"), timed_out=True),
    ],
)
def test_failed_page_discards_batch(tail: Reply) -> None:
    plan, slot = begin(Probe.POSTS, "A")
    replay = Replay([listing("page", [VIDEO], more=1), tail])
    out = replay.run(plan, slot, T, end=3)
    assert out.failure and out.additions is None


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (Reply(Request("goto", STATUS, T), challenge=True), "VERIFY"),
        (Reply(Request("goto", STATUS, T), http=401), "AUTH"),
        (Reply(Request("goto", STATUS, T), http=403), "BLOCKED"),
        (Reply(Request("goto", STATUS, T), http=429), "LIMIT"),
    ],
)
def test_shared_pause(reply: Reply, expected: str) -> None:
    plan, slot = begin(Probe.LIVE, "A")
    replay = Replay([reply])
    assert replay.run(plan, slot, T, end=2).failure == expected
    assert not plan.start(Probe.POSTS, "other", 300)
    assert plan.start(Probe.BILI, "other", 300)
    assert len(replay.calls) == 1


def test_cooldown_and_recovery() -> None:
    plan, slot = begin(Probe.POSTS, "A")
    replay = Replay([replace(listing("page", [VIDEO]), http=429, retry_after=90)])
    assert replay.run(plan, slot, T, end=5).failure == "LIMIT"
    assert not plan.start(Probe.LIVE, T.account, 94)
    live = plan.start(Probe.LIVE, T.account, 95)
    assert live
    recovered = Replay([status("goto", [ONLINE])])
    assert recovered.run(plan, live, T, end=96).live == LiveState.LIVE
    assert len(recovered.calls) == 1


@pytest.mark.parametrize("target", [replace(T, revision=2), replace(T, lease=2)])
def test_stale(target: Target) -> None:
    plan, slot = begin(Probe.LIVE, "A")
    replay = Replay([status("goto", [ONLINE])])
    assert replay.run(plan, slot, target, end=1).failure == "STALE"
    assert not plan.active


def test_request_contracts() -> None:
    assert Request("request", PLAY, T).identity_params() == {"room_id": "42"}
    assert Request("request", INIT, T).identity_params() == {"id": "42"}
    assert Request("goto", STATUS, T).identity_params() == {"user_ids": "13"}
    assert Request("request", REFLOW, T, provider_room_id="88").identity_params() == {
        "room_id": "88",
        "sec_user_id": "sec",
    }
    assert Request("page", POST, T, "21").identity_params() == {
        "sec_user_id": "sec",
        "max_cursor": "21",
    }
    lean = Request("lean_page", POST, T)
    for kind in ("image", "font", "media"):
        assert not lean.include_resource(kind, optional=True)
        assert lean.include_resource(kind)
        assert Request("page", POST, T).include_resource(kind, optional=True)
    for kind in ("script", "document", "xhr", "fetch", "verification"):
        assert lean.include_resource(kind, optional=True)


@pytest.mark.parametrize(
    "url",
    [
        "https://unrelated.invalid" + POST,
        "https://www.douyin.com" + POST + "extra",
        "http://www.douyin.com" + POST,
    ],
)
def test_wrong_response_origin(url: str) -> None:
    plan, slot = begin(Probe.POSTS, "B")
    replay = Replay([replace(listing("lean_page", [VIDEO]), response_url=url)])
    assert replay.run(plan, slot, T, end=301).failure == "MISMATCH"


def test_no_false_success_on_bad_structure() -> None:
    plan, slot = begin(Probe.LIVE, "B")
    replay = Replay([Reply(Request("request", STATUS, T), {"status_code": 0, "data": []})])
    out = replay.run(plan, slot, T, end=32, resolve=True)
    assert out.failure == "INVALID" and out.live == LiveState.UNKNOWN


def test_same_session_verification_recovery() -> None:
    plan, slot = begin(Probe.POSTS, "B")
    replay = Replay(
        [
            listing("lean_page", [VIDEO], more=1),
            replace(listing("lean_page", [IMAGE], "21"), challenge=True),
        ]
    )
    out = replay.run(plan, slot, T, end=301)
    assert out.failure == "VERIFY" and out.additions is None
    assert not plan.start(Probe.LIVE, T.account, 302)
    plan.verified(Probe.POSTS)
    live = plan.start(Probe.LIVE, T.account, 303)
    assert live
    assert Replay([status("goto", [])]).run(plan, live, T, end=304).live == LiveState.OFFLINE
    resumed = plan.start(Probe.POSTS, T.account, 600)
    assert resumed
    out = Replay([listing("request", [VIDEO, IMAGE])]).run(
        plan, resumed, T, end=601, known=frozenset({"10"})
    )
    assert out.additions == frozenset({("11", PublicationKind.IMAGE_TEXT)})
