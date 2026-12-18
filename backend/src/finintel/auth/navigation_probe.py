"""仅限手动启用的本机诊断。事件即时归类，原始数据不落盘。"""

import asyncio
import hashlib
import logging
import os
import re
import stat
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import CDPSession, Error, Page

from finintel.auth.verification_followup import home_script_candidate

HOME = "https://www.douyin.com/"
MARKER = Path("/tmp/finintel-navigation-once")


def claim() -> bool:
    try:
        info = MARKER.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or not 0 <= time.time() - info.st_mtime <= 900
        ):
            return False
        MARKER.unlink()
        return True
    except OSError:
        return False


def tags(label: str) -> str:
    words = set(re.findall(r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", label).lower()))
    return (
        "_".join(
            x
            for x in (
                "passport",
                "verify",
                "verifycenter",
                "captcha",
                "security",
                "sdk",
                "data",
                "web",
                "get",
                "set",
                "report",
                "collect",
                "performance",
                "monitor",
                "log",
                "event",
                "error",
                "success",
                "callback",
                "check",
                "result",
                "post",
                "trace",
                "load",
                "request",
                "send",
                "upload",
                "feedback",
                "resource",
                "init",
                "script",
                "static",
                "config",
                "ticket",
                "code",
                "validate",
                "token",
                "update",
                "client",
                "record",
                "track",
                "dispatch",
                "xhr",
                "common",
                "index",
                "cdn",
                "bytedance",
                "slardar",
                "byte",
                "account",
                "sms",
                "login",
                "sec",
                "metric",
                "image",
                "health",
                "info",
                "risk",
                "plugin",
                "fingerprint",
                "version",
                "html",
                "js",
                "jsdelivr",
                "map",
                "fallback",
                "download",
                "telemetry",
                "stats",
            )
            if x in words
        )
        or "other"
    )


def endpoint_label(path: str) -> str:
    vocabulary = frozenset(
        [
            "account",
            "acs",
            "action",
            "additional",
            "ajax",
            "api",
            "assist",
            "auth",
            "bind",
            "biz",
            "business",
            "by",
            "callback",
            "captcha",
            "center",
            "challenge",
            "check",
            "checkdata",
            "checkverify",
            "client",
            "code",
            "collect",
            "common",
            "config",
            "confirm",
            "control",
            "data",
            "decision",
            "detail",
            "device",
            "dispatch",
            "double",
            "email",
            "encrypt",
            "env",
            "environment",
            "error",
            "event",
            "exchange",
            "face",
            "feedback",
            "final",
            "flow",
            "gate",
            "general",
            "get",
            "id",
            "identity",
            "info",
            "init",
            "life",
            "live",
            "log",
            "login",
            "main",
            "middle",
            "mobile",
            "mode",
            "monitor",
            "multi",
            "need",
            "new",
            "one",
            "only",
            "operation",
            "origin",
            "param",
            "params",
            "pass",
            "passport",
            "platform",
            "post",
            "process",
            "protect",
            "query",
            "real",
            "record",
            "redirect",
            "refresh",
            "region",
            "register",
            "related",
            "relation",
            "report",
            "request",
            "result",
            "risk",
            "safe",
            "safety",
            "save",
            "scene",
            "sdk",
            "sec",
            "second",
            "security",
            "send",
            "server",
            "service",
            "session",
            "set",
            "sms",
            "status",
            "step",
            "submit",
            "sync",
            "system",
            "telemetry",
            "ticket",
            "token",
            "track",
            "two",
            "type",
            "unbind",
            "universal",
            "update",
            "upload",
            "user",
            "v1",
            "v2",
            "v3",
            "validate",
            "validation",
            "verification",
            "verify",
            "verifycenter",
            "verifydata",
            "way",
            "web",
            "webid",
        ]
    )

    def segment(value: str) -> str:
        if not re.fullmatch(r"[a-z0-9_]{1,40}", value):
            return "other"
        return "_".join(word if word in vocabulary else "other" for word in value.split("_")[:6])

    return "__".join(segment(x) for x in path.strip("/").split("/")[:4]) + (
        "_slash" if path.endswith("/") else "_end"
    )


def resource_id(host: str, path: str) -> str:
    return hashlib.sha256((host + path).encode()).hexdigest()


def request_type(req: dict[str, Any]) -> str:
    mime = next((v for k, v in req.get("headers", {}).items() if k.lower() == "content-type"), "")
    return {
        "application/json": "json",
        "application/x-www-form-urlencoded": "form",
        "text/plain": "text",
        "application/octet-stream": "binary",
        "": "absent",
    }.get(mime.lower().split(";")[0].strip(), "other")


def passport_script_shape(path: str, query: str) -> str | None:
    if not {"passport", "web"}.issubset(re.split(r"[^a-z0-9]+", path.lower())):
        return None
    kind = "js" if path.endswith(".js") else "route"
    return kind + ("_query" if query else "_plain")


class NavigationProbe:
    def __init__(self, run: str) -> None:
        self.run = run
        self.session: CDPSession | None = None
        self.after = False
        self.left = 72
        self.before: int | None = None
        self.entry: str | None = None

    def entry_finished(self, url: str) -> None:
        if self.session and self.after and home_script_candidate(url):
            self.entry = resource_id(url, "")
            self.record("entry", "finished")

    def fault(self, error: Error) -> None:
        if not self.session or not self.after or not self.left:
            return
        name = error.name or ""
        kind = name if name in {"TypeError", "ReferenceError", "SyntaxError", "Error"} else "other"
        stack = (error.stack or "")[:8192]
        frames = re.findall(r"https://[a-zA-Z0-9_./-]+\.js(?=:\d+:\d+)", stack)
        linked = any(resource_id(src, "") == self.entry for src in frames)
        self.record("fault", kind + ("_entry" if linked else "_unlinked"))

    def record(self, stage: str, detail: str) -> None:
        if self.left > 0:
            self.left -= 1
            logging.getLogger(__name__).warning(
                "dy_probe run=%s after=%d stage=%s detail=%s", self.run, self.after, stage, detail
            )

    def network(self, event: dict[str, Any]) -> None:
        if not self.left:
            return
        req = event["request"]
        try:
            u = urlsplit(req["url"])
        except ValueError:
            return
        if u.scheme != "https":
            return
        if u.netloc == "verify.snssdk.com" and u.path == "/captcha/verify":
            self.after = True
        if not self.after and not (event.get("type") == "Script" and "verify" in u.path):
            return
        if self.after and u.netloc == "www.douyin.com":
            self.record("home", "root" if u.path == "/" else tags(u.path))
        passport = (
            passport_script_shape(u.path, u.query)
            if self.after and event.get("type") == "Script" and req["method"] == "GET"
            else None
        )
        if not (
            passport
            or u.netloc == "verify.zijieapi.com"
            or "captcha" in u.path
            or "verify" in u.path
        ):
            return
        stack = event.get("initiator", {}).get("stack", {})
        callers: list[str] = []
        linked = False
        for _ in range(5):
            for frame in stack.get("callFrames", [])[:20]:
                raw = frame.get("url", "")
                if self.entry and resource_id(raw, "") == self.entry:
                    linked = True
                src = raw.split("?")[0]
                source = "home" if src == HOME else tags(src)
                label = source + "_" + tags(frame.get("functionName", ""))
                if label not in callers:
                    callers.append(label)
            stack = stack.get("parent", {})
        if passport:
            self.record("passport", passport + ("_via_entry" if linked else "_unlinked"))
            if re.fullmatch(r"[a-z0-9.-]{1,253}", u.netloc):
                self.record("passport_host", resource_id(u.netloc, ""))
                if passport == "js_plain" and re.fullmatch(r"/[a-zA-Z0-9_./-]{1,2048}", u.path):
                    self.record("passport_asset", resource_id(u.netloc, u.path))
            self.record("passport_path", endpoint_label(u.path))
            self.record("passport_stack", "__".join(callers[:4]) or "absent")
            return
        method = {"POST": "post", "OPTIONS": "preflight", "GET": "read"}.get(req["method"], "other")
        if u.netloc == "verify.zijieapi.com":
            self.record("endpoint", endpoint_label(u.path) + "_" + method + "_" + request_type(req))
            self.record("route_id", resource_id(u.netloc, u.path))
            for key, value in req.get("headers", {}).items():
                if key.lower() == "access-control-request-headers":
                    known = {
                        "content-type",
                        "x-requested-with",
                        "x-tt-passport-csrf-token",
                        "x-tt-token",
                        "x-tt-trace-id",
                        "x-tt-passport-verify-token",
                        "x-tt-passport-ticket",
                        "x-tt-passport-csrf-token-default",
                        "x-tt-passport-verify",
                        "x-tt-passport-data",
                        "x-tt-passport",
                        "x-csrftoken",
                        "x-tt-webid",
                        "x-tt-logid",
                        "x-tt-verify-id",
                    }
                    for name in value.lower().split(",")[:8]:
                        self.record("cors", name.strip() if name.strip() in known else "other")
        if u.path.endswith(".js") and all(k in u.path for k in ("captcha", "security", "client")):
            self.record("asset_id", resource_id(u.netloc, u.path))
            self.record("domain_id", resource_id(u.netloc, ""))
            self.record("asset", tags(u.path) + ("_query" if u.query else "_plain"))
            # 仅区分公共静态 CDN 家族，禁止输出完整地址。
            if re.fullmatch(
                r"(?:lf[0-9]*-)?static[0-9]*[.][a-z-]{3,22}[.](?:com|cn|net)", u.netloc
            ):
                self.record("cdn", u.netloc.split(".")[-2])
        self.record(method, tags(u.path) + "_via_" + "__".join(callers[:6]))

    def storage(self, event: dict[str, Any]) -> None:
        if self.after:
            area = event["storageId"]
            if area.get("securityOrigin") == HOME.rstrip("/"):
                self.record("storage", "local" if area.get("isLocalStorage") else "session")

    async def snapshot(self, page: Page) -> None:
        if not self.session or page.url != HOME:
            return
        try:
            items = await page.context.cookies([HOME])
            state = hash(tuple(sorted((c["name"], c["value"]) for c in items)))
            if self.before is not None:
                self.record("cookies", "same" if self.before == state else "changed")
            else:
                self.record("cookies", "baseline")
            self.before = state
        except Error:
            self.record("cookies", "unavailable")

    async def start(self, page: Page) -> None:
        if not await asyncio.to_thread(claim):
            return
        try:
            session = await page.context.new_cdp_session(page)
            self.session = session
            session.on("Network.requestWillBeSent", self.network)
            session.on(
                "Page.frameRequestedNavigation", lambda _: self.record("navigation", "intent")
            )
            for kind in ("Added", "Updated", "Removed"):
                session.on("DOMStorage.domStorageItem" + kind, self.storage)
            await session.send("Page.enable")
            await session.send("Network.enable", {"maxPostDataSize": 0})
            await session.send("DOMStorage.enable")
            self.record("started", "ready")
        except Error:
            self.record("start", "unavailable")
