"""本人扫码期间，验证服务显式引用的图片只可由原上下文短暂读取。"""

import hashlib
import json
import re
import time
from dataclasses import dataclass

from finintel.auth.platform_credentials import Platform
from finintel.auth.verification_followup import (
    FORM,
    PASSPORT_SCRIPT,
    SCRIPTS,
    home_script_candidate,
    verification_result,
)

_IMAGE = re.compile(
    r"https://[a-z0-9-]{1,63}\.(?:byteimg\.com|douyinpic\.com|bytegoofy\.com)"
    r"/[^#\\\x00-\x20\x7f]{1,4096}"
)


def image_candidate(platform: Platform, url: str) -> bool:
    return platform == "douyin" and bool(_IMAGE.fullmatch(url)) and ".." not in url.split("?")[0]


def digest(text: str) -> bytes:
    return hashlib.sha256(text.encode()).digest()


@dataclass
class FollowupGrant:
    expires: float
    remaining: set[str]
    # 仅在原入口脚本通过响应校验后启用，三个并发读取分别占用名额。
    passport_files: set[bytes] | None = None


class ImagePermissions:
    def __init__(self) -> None:
        self.verified: dict[bytes, FollowupGrant] = {}
        self.delivered: dict[bytes, float] = {}
        self.active: dict[bytes, tuple[float, set[bytes]]] = {}

    def replace(self, scope: str, body: bytes) -> None:
        self.verified.pop(digest(scope), None)
        self.active.pop(digest(scope), None)
        self.delivered.pop(digest(scope), None)
        if len(body) > 512 * 1024:
            return
        try:
            stack = [json.loads(body)]
        except (ValueError, RecursionError):
            return
        links: set[bytes] = set()
        while stack and len(links) < 8:
            item = stack.pop()
            if isinstance(item, dict):
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, str) and image_candidate("douyin", item):
                links.add(digest(item))
        if links:
            now = time.monotonic()
            self.active = {k: v for k, v in self.active.items() if v[0] > now}
            if len(self.active) < 8:
                self.active[digest(scope)] = now + 60, links

    def take(self, scope: str, url: str) -> bool:
        current = self.active.get(digest(scope))
        key = digest(url)
        if current is None or current[0] <= time.monotonic() or key not in current[1]:
            return False
        current[1].remove(key)
        return True

    def mark_delivery(self, scope: str) -> None:
        now = time.monotonic()
        self.delivered = {k: v for k, v in self.delivered.items() if v > now}
        if len(self.delivered) < 8:
            self.delivered[digest(scope)] = now + 300

    def consume_delivery(self, scope: str) -> bool:
        return self.delivered.pop(digest(scope), 0.0) > time.monotonic()

    def finish_submission(self, scope: str, body: bytes) -> None:
        now = time.monotonic()
        self.verified = {k: v for k, v in self.verified.items() if v.expires > now}
        key = digest(scope)
        self.verified.pop(key, None)
        if len(self.verified) < 8 and verification_result(body) == "code_201_success":
            self.verified[key] = FollowupGrant(now + 10, {FORM, *SCRIPTS})

    def grant_home_script(self, scope: str, body: bytes) -> bool:
        current = self.verified.get(digest(scope))
        if (
            not current
            or current.expires <= time.monotonic()
            or FORM in current.remaining
            or len(body) > 524288
        ):
            return False
        try:
            stack = [json.loads(body)]
        except (ValueError, RecursionError):
            return False
        links: set[str] = set()
        while stack:
            value = stack.pop()
            if isinstance(value, dict):
                stack.extend(value.values())
            elif isinstance(value, list):
                stack.extend(value)
            elif isinstance(value, str) and home_script_candidate(value):
                links.add(digest(value).hex())
                if len(links) > 1:
                    return False
        current.remaining.update(links)
        return bool(links)

    def take_followup(self, scope: str, key: str, *, url: str = "") -> FollowupGrant | None:
        grant = self.verified.get(digest(scope))
        if not grant or grant.expires <= time.monotonic():
            return None
        if key == PASSPORT_SCRIPT:
            files = grant.passport_files
            asset = digest(url)
            if not url or files is None or len(files) >= 3 or asset in files:
                return None
            files.add(asset)
        elif key in grant.remaining:
            grant.remaining.remove(key)
        else:
            return None
        return grant

    def is_current(self, scope: str, grant: FollowupGrant) -> bool:
        return self.verified.get(digest(scope)) is grant and grant.expires > time.monotonic()
