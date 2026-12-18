"""轮询候选的离线请求契约和响应回放。只有内存夹具，没有网络传输入口。"""

import re
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

from .douyin_web import parse_douyin_reflow_payload, parse_douyin_user_live_status_payload
from .models import LiveState, PlatformError, PublicationKind
from .poll_comparison import Page, Probe, Schedule, Slot, new_posts

type Mode = Literal["request", "goto", "page", "lean_page"]
type Failure = Literal[
    "AUTH",
    "VERIFY",
    "LIMIT",
    "TIMEOUT",
    "INVALID",
    "MISMATCH",
    "STALE",
    "INCOMPLETE",
    "BLOCKED",
    "RESTRICTED",
]
PLAY = "/xlive/web-room/v2/index/getRoomPlayInfo"
INIT = "/room/v1/Room/room_init"
STATUS = "/webcast/distribution/check_user_live_status/"
REFLOW = "/webcast/room/reflow/info/"
POST = "/aweme/v1/web/aweme/post/"
HOSTS = {
    PLAY: "api.live.bilibili.com",
    INIT: "api.live.bilibili.com",
    STATUS: "live.douyin.com",
    REFLOW: "webcast.amemv.com",
    POST: "www.douyin.com",
}
ROUTES: dict[tuple[Probe, str], tuple[Mode, str]] = {
    (Probe.BILI, "A"): ("request", PLAY),
    (Probe.BILI, "B"): ("request", INIT),
    (Probe.LIVE, "A"): ("goto", STATUS),
    (Probe.LIVE, "B"): ("request", STATUS),
    (Probe.POSTS, "A"): ("page", POST),
    (Probe.POSTS, "B"): ("lean_page", POST),
    (Probe.POSTS, "C"): ("request", POST),
}


@dataclass(frozen=True)
class Target:
    account: str
    uid: str
    sec_uid: str = ""
    room_id: str = ""
    revision: int = 1
    lease: int = 1


@dataclass(frozen=True)
class Request:
    mode: Mode
    path: str
    target: Target = field(repr=False)
    cursor: str | None = None
    provider_room_id: str | None = None

    def identity_params(self) -> dict[str, str]:
        """只描述离线匹配所需的目标参数，不生成可发送的签名请求。"""
        if self.path in (PLAY, INIT):
            return {"room_id" if self.path == PLAY else "id": self.target.room_id}
        if self.path == STATUS:
            return {"user_ids": self.target.uid}
        if self.path == REFLOW:
            return {"room_id": _id(self.provider_room_id), "sec_user_id": self.target.sec_uid}
        if self.path == POST:
            return {"sec_user_id": self.target.sec_uid, "max_cursor": self.cursor or "0"}
        raise Rejected("MISMATCH")

    def include_resource(self, kind: str, *, optional: bool = False) -> bool:
        """仅在优化主页组排除已确认非必要的资源，验证及未知资源默认保留。"""
        return not (self.mode == "lean_page" and optional and kind in {"image", "font", "media"})


@dataclass(frozen=True)
class Reply:
    request: Request
    body: dict[str, object] = field(default_factory=dict, repr=False)
    http: int = 200
    retry_after: int | None = None
    challenge: bool = False
    response_url: str | None = field(default=None, repr=False)
    redirected: bool = False
    timed_out: bool = False
    covered: bool = False  # 夹具中已独立核对回看范围


@dataclass(frozen=True)
class Result:
    failure: Failure | None = None
    live: LiveState = LiveState.UNKNOWN
    binding: str | None = None
    additions: frozenset[tuple[str, PublicationKind]] | None = None


class Rejected(Exception):
    def __init__(self, reason: Failure, wait: int = 0):
        self.reason = reason
        self.wait = wait
        super().__init__(reason)


def _id(value: object) -> str:
    if type(value) not in (str, int) or not re.fullmatch("[1-9][0-9]*", str(value)):
        raise Rejected("INVALID")
    return str(value)


def _paired(item: dict[str, object], key: str) -> str:
    values = {_id(item[k]) for k in (key, key + "_str") if k in item}
    if len(values) != 1:
        raise Rejected("INVALID")
    return values.pop()


def _check_status(payload: dict[str, object], uid: str) -> str | None:
    groups = payload.get("data")
    if not isinstance(groups, list) or not groups:
        raise Rejected("INVALID")
    matched = False
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("user_live"), list):
            raise Rejected("INVALID")
        for item in group["user_live"]:
            if not isinstance(item, dict):
                raise Rejected("INVALID")
            user = _paired(item, "user_id")
            status = item.get("live_status")
            if type(status) is not int or status not in (0, 1):
                raise Rejected("INVALID")
            if status:
                _paired(item, "room_id")
            if user == uid:
                if matched:
                    raise Rejected("INVALID")
                matched = True
    status_result = parse_douyin_user_live_status_payload(payload, expected_user_id=uid)
    return status_result.provider_room_id if status_result.status == 1 else None


def _bili(payload: dict[str, object], target: Target) -> Result:
    data = payload.get("data")
    if not isinstance(data, dict):
        raise Rejected("INVALID")
    if _id(data.get("uid")) != target.uid or _id(data.get("room_id")) != target.room_id:
        raise Rejected("MISMATCH")
    if any(data.get(flag) is not False for flag in ("is_hidden", "is_locked", "encrypted")):
        raise Rejected("RESTRICTED")
    status = data.get("live_status")
    if type(status) is not int or status not in (0, 1, 2):
        raise Rejected("INVALID")
    return Result(live=LiveState.LIVE if status == 1 else LiveState.OFFLINE)


def _kind(item: dict[str, object]) -> PublicationKind:
    if any(isinstance(item.get(k), dict) and item[k] for k in ("article_info", "article")):
        return PublicationKind.ARTICLE
    images = item.get("images")
    info = item.get("image_post_info")
    if isinstance(info, dict) and not images:
        images = info.get("images")
    if (
        (isinstance(images, list) and images)
        or item.get("aweme_type") in (2, 68)
        or str(item.get("media_type")) == "2"
    ):
        return PublicationKind.IMAGE_TEXT
    if isinstance(item.get("video"), dict) and item["video"]:
        return PublicationKind.VIDEO
    raise Rejected("INVALID")


@dataclass
class Replay:
    """按顺序消费合成回执。请求路径、模式、账号快照和分页位置必须完全匹配。"""

    replies: list[Reply] = field(repr=False)
    calls: list[Request] = field(default_factory=list, init=False)

    def read(self, request: Request) -> dict[str, object]:
        index = len(self.calls)
        if index >= len(self.replies):
            raise Rejected("INCOMPLETE")
        reply = self.replies[index]
        self.calls.append(request)
        if reply.request.target != request.target:
            raise Rejected("STALE")
        if reply.request != request:
            raise Rejected("MISMATCH")
        if reply.redirected:
            raise Rejected("MISMATCH")
        if reply.response_url is not None:
            url = urlsplit(reply.response_url)
            if (url.scheme, url.netloc, url.path) != ("https", HOSTS[request.path], request.path):
                raise Rejected("MISMATCH")
        if reply.timed_out:
            raise Rejected("TIMEOUT")
        payload = reply.body
        code = payload.get("code" if request.path in (PLAY, INIT) else "status_code")
        if reply.http in (429, 412) or code == -412 or code == 429:
            raise Rejected("LIMIT", max(0, reply.retry_after or 0))
        if reply.challenge:
            raise Rejected("VERIFY")
        if reply.http == 401 or code == -101:
            raise Rejected("AUTH")
        if reply.http == 403:
            raise Rejected("BLOCKED")
        if not 200 <= reply.http < 300 or type(code) is not int or code != 0:
            raise Rejected("INVALID")
        return payload

    def posts(self, request: Request, known: frozenset[str], page_limit: int) -> Result:
        kinds: dict[str, PublicationKind] = {}
        pages: list[Page] = []
        cursors: set[str] = set()
        for _ in range(page_limit):
            payload = self.read(request)
            items = payload.get("aweme_list")
            more = payload.get("has_more")
            if not isinstance(items, list) or type(more) is not int or more not in (0, 1):
                raise Rejected("INVALID")
            ids = []
            for item in items:
                if not isinstance(item, dict):
                    raise Rejected("INVALID")
                author = item.get("author")
                if not isinstance(author, dict) or author.get("sec_uid") != request.target.sec_uid:
                    raise Rejected("MISMATCH")
                key = _id(item.get("aweme_id"))
                kind = _kind(item)
                if kinds.setdefault(key, kind) != kind:
                    raise Rejected("INVALID")
                ids.append(key)
            cursor = _id(payload.get("max_cursor")) if more else None
            pages.append(Page(request.target.sec_uid, tuple(ids), cursor))
            if cursor is not None and (not ids or cursor in cursors):
                raise Rejected("INCOMPLETE")
            if cursor is None or self.replies[len(self.calls) - 1].covered:
                additions = new_posts(request.target.sec_uid, known, pages, covered=True)
                if additions is None:
                    raise Rejected("INCOMPLETE")
                return Result(additions=frozenset((key, kinds[key]) for key in additions))
            cursors.add(cursor)
            request = Request(request.mode, POST, request.target, cursor)
        raise Rejected("INCOMPLETE")

    def run(
        self,
        plan: Schedule,
        slot: Slot,
        target: Target,
        *,
        end: int,
        resolve: bool = False,
        known: frozenset[str] = frozenset(),
        page_limit: int | None = None,
    ) -> Result:
        if self.calls or plan.active.get(slot.probe.platform) != slot or end < slot.second:
            raise ValueError("回放须使用当前轮次及未消费的夹具")
        try:
            if target.account != slot.account or target.revision < 0 or target.lease <= 0:
                raise Rejected("STALE")
            _id(target.uid)
            if slot.probe == Probe.BILI:
                _id(target.room_id)
            elif not target.sec_uid.strip():
                raise Rejected("INVALID")
            mode, path = ROUTES[slot.probe, slot.group]
            request = Request(mode, path, target)
            if slot.probe == Probe.POSTS:
                result = self.posts(
                    request, known, len(self.replies) if page_limit is None else page_limit
                )
            elif slot.probe == Probe.BILI:
                result = _bili(self.read(request), target)
            else:
                room = _check_status(self.read(request), target.uid)
                if room is None:
                    result = Result(live=LiveState.OFFLINE)
                elif not resolve:
                    result = Result(live=LiveState.LIVE)
                else:
                    data = self.read(Request(mode, REFLOW, target, provider_room_id=room))
                    body = data.get("data")
                    detail = body.get("room") if isinstance(body, dict) else None
                    if (
                        not isinstance(detail, dict)
                        or _paired(detail, "id") != room
                        or type(detail.get("status")) is not int
                        or detail.get("status") != 2
                    ):
                        raise Rejected("MISMATCH")
                    owner = detail.get("owner")
                    if not isinstance(owner, dict) or owner.get("sec_uid") != target.sec_uid:
                        raise Rejected("MISMATCH")
                    _id(owner.get("web_rid"))
                    parsed = parse_douyin_reflow_payload(
                        data, expected_provider_room_id=room, expected_sec_uid=target.sec_uid
                    )
                    result = Result(live=LiveState.LIVE, binding=parsed.web_rid)
        except Rejected as error:
            pause = error.reason in ("VERIFY", "AUTH", "BLOCKED") or (
                error.reason == "LIMIT" and not error.wait
            )
            plan.finish(slot, end, retry_after=error.wait, verification=pause)
            return Result(error.reason)
        except (PlatformError, ValueError):
            result = Result("INVALID")
        plan.finish(slot, end)
        return result
