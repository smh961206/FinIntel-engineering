from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode

from cryptography.exceptions import InvalidTag
from playwright.sync_api import BrowserContext, Page, sync_playwright
from segno import make as make_qr

from .auth import EncryptedStorageStateStore
from .capture_security import scope_storage_state
from .models import ErrorCode, Platform, PlatformError

KEY_ID = "poc03-stage-b-v1"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


@dataclass(frozen=True)
class LoginRun:
    platform: Platform
    target_url: str
    credential_id: str
    state_dir: Path
    key_file: Path
    output_dir: Path
    approval_reference: str
    timeout_s: int = 900


@dataclass(frozen=True)
class SessionAuthorization:
    identity: dict[str, Any]
    storage_state: dict[str, Any] = field(repr=False)


class SessionStateStatus(StrEnum):
    STORED = "STORED"
    EXPIRED = "EXPIRED"
    MISSING = "MISSING"
    UNREADABLE = "UNREADABLE"


class SessionSource(StrEnum):
    STORED = "STORED"
    QR_SCAN = "QR_SCAN"


@dataclass(frozen=True)
class SessionResult:
    storage_state: dict[str, Any] = field(repr=False)
    auth: dict[str, Any]
    source: SessionSource
    initial_state_status: SessionStateStatus
    state_path: Path

    @property
    def state_reused(self) -> bool:
        return self.source == SessionSource.STORED

    @property
    def qr_scan_used(self) -> bool:
        return self.source == SessionSource.QR_SCAN


def _key(run: LoginRun, *, create: bool) -> bytes:
    if not run.key_file.exists():
        if not create:
            raise FileNotFoundError("storage-state key is missing")
        run.key_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor = run.key_file.open("xb")
        try:
            descriptor.write(secrets.token_bytes(32))
            descriptor.flush()
        finally:
            descriptor.close()
        run.key_file.chmod(0o600)
    key = run.key_file.read_bytes()
    if len(key) != 32:
        raise ValueError("storage-state key must be exactly 32 bytes")
    return key


def _store(run: LoginRun, *, create_key: bool = True) -> EncryptedStorageStateStore:
    return EncryptedStorageStateStore(
        root=run.state_dir,
        platform=run.platform,
        credential_id=run.credential_id,
        key_id=KEY_ID,
        key=_key(run, create=create_key),
    )


@contextmanager
def _session_lock(run: LoginRun) -> Iterator[None]:
    run.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = run.state_dir / f".{run.platform.value}-{run.credential_id}.lock"
    descriptor = os.open(lock_path, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _inspect_stored_state(
    store: EncryptedStorageStateStore,
) -> tuple[SessionStateStatus, dict[str, Any] | None]:
    if not store.path.exists():
        return SessionStateStatus.MISSING, None
    try:
        return SessionStateStatus.STORED, store.load()
    except (InvalidTag, OSError, ValueError):
        return SessionStateStatus.UNREADABLE, None


def _restore_previous_state(path: Path, previous: bytes | None) -> None:
    if previous is None:
        path.unlink(missing_ok=True)
        return
    temporary = path.with_suffix(".restore.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(previous)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    os.replace(temporary, path)
    os.chmod(path, 0o600)


def ensure_authorized_session(
    run: LoginRun,
    *,
    validate: Callable[[], dict[str, Any]],
    authorize_with_qr: Callable[[], SessionAuthorization | None] | None = None,
) -> SessionResult:
    """Reuse a valid encrypted session, or obtain and persist one by QR scan.

    Callers must ensure the user has approved the target platform and account
    before invoking the QR path. Validation and authorization run under one
    credential lock so concurrent workers cannot show separate QR codes.
    """

    with _session_lock(run):
        state_file = state_path(run)
        previous_state = state_file.read_bytes() if state_file.exists() else None
        key_existed = run.key_file.exists()
        if state_file.exists():
            try:
                candidate_store = _store(run, create_key=False)
                initial_status, stored_state = _inspect_stored_state(candidate_store)
            except (InvalidTag, OSError, ValueError):
                initial_status = SessionStateStatus.UNREADABLE
                stored_state = None
        else:
            initial_status = SessionStateStatus.MISSING
            stored_state = None
        if stored_state is not None:
            scoped_stored = scope_storage_state(run.platform, stored_state)
            if not scoped_stored.has_platform_state:
                initial_status = SessionStateStatus.UNREADABLE
                stored_state = None
            else:
                stored_state = scoped_stored.state
        if stored_state is not None:
            try:
                auth = validate()
            except PlatformError as exc:
                if exc.code != ErrorCode.AUTH_EXPIRED:
                    raise
                initial_status = SessionStateStatus.EXPIRED
            else:
                if auth.get("status") != "VALID":
                    raise PlatformError(
                        ErrorCode.AUTH_EXPIRED,
                        f"{run.platform.value} stored session did not validate",
                        retryable=False,
                    )
                return SessionResult(
                    storage_state=stored_state,
                    auth=auth,
                    source=SessionSource.STORED,
                    initial_state_status=initial_status,
                    state_path=state_file,
                )

        if authorize_with_qr is None:
            raise PlatformError(
                ErrorCode.AUTH_EXPIRED,
                f"{run.platform.value} requires a QR scan",
                retryable=False,
            )
        authorization = authorize_with_qr()
        if authorization is None:
            raise PlatformError(
                ErrorCode.AUTH_EXPIRED,
                f"{run.platform.value} QR authorization did not complete",
                retryable=False,
            )

        # EncryptedStorageStateStore.save is atomic and only runs after a complete QR flow.
        # A failed or abandoned scan therefore leaves the prior file intact.
        store = _store(run)
        scoped_authorization = scope_storage_state(run.platform, authorization.storage_state)
        if not scoped_authorization.has_platform_state:
            raise PlatformError(
                ErrorCode.AUTH_EXPIRED,
                f"{run.platform.value} authorization returned no in-scope session state",
                retryable=False,
            )
        scoped_state = scoped_authorization.state
        store.save(scoped_state)
        try:
            persisted_state = scope_storage_state(run.platform, store.load()).state
            auth = validate()
        except Exception:
            _restore_previous_state(state_file, previous_state)
            if not key_existed:
                run.key_file.unlink(missing_ok=True)
            raise
        if auth.get("status") != "VALID":
            _restore_previous_state(state_file, previous_state)
            if not key_existed:
                run.key_file.unlink(missing_ok=True)
            raise PlatformError(
                ErrorCode.AUTH_EXPIRED,
                f"{run.platform.value} new session did not validate",
                retryable=False,
            )
        return SessionResult(
            storage_state=persisted_state,
            auth=auth,
            source=SessionSource.QR_SCAN,
            initial_state_status=initial_status,
            state_path=store.path,
        )


def state_path(run: LoginRun) -> Path:
    return run.state_dir / f"{run.platform.value}-{run.credential_id}.state.enc"


def _bilibili_identity(context: BrowserContext) -> dict[str, Any] | None:
    from .stage_b2 import _get_json

    payload, _redirects = _get_json(
        context,
        "https://api.bilibili.com/x/web-interface/nav",
        headers={"Referer": "https://www.bilibili.com/"},
    )
    data = _as_dict(payload.get("data"))
    if payload.get("code") != 0 or data.get("isLogin") is not True:
        return None
    return {
        "platform_creator_id": str(data.get("mid", "")),
        "identity_label": str(data.get("uname", ""))[:120],
        "auth_verified_by": "official_web_nav_api",
    }


def _douyin_identity(
    context: BrowserContext,
    page: Page,
    target_url: str,
) -> dict[str, Any] | None:
    cookie_names = {
        str(cookie.get("name", ""))
        for cookie in context.cookies()
        if str(cookie.get("domain", "")).endswith("douyin.com")
    }
    if "sessionid" not in cookie_names:
        return None
    title = page.title().strip()
    if not title or title.lower().startswith("loading "):
        return None
    identity_label = re.sub(r"的抖音(?:\s*-\s*抖音)?$", "", title).strip()
    creator_id = target_url.rstrip("/").rsplit("/", 1)[-1]
    return {
        "platform_creator_id": creator_id,
        "identity_label": identity_label[:120],
        "auth_verified_by": "official_web_session_and_profile_page",
    }


def _bilibili_login(
    browser: Any,
    run: LoginRun,
    status_path: Path,
    qr_path: Path,
) -> SessionAuthorization:
    from .stage_b2 import _get_json, _new_context

    context = _new_context(browser)
    page = context.new_page()
    try:
        page.goto(
            "https://passport.bilibili.com/login",
            wait_until="domcontentloaded",
            timeout=90_000,
        )
        page.wait_for_timeout(2_000)
        payload, _redirects = _get_json(
            context,
            "https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
            headers={"Referer": "https://passport.bilibili.com/login"},
        )
        data = _as_dict(payload.get("data"))
        qr_url = str(data.get("url", ""))
        qr_key = str(data.get("qrcode_key", ""))
        if not qr_url.startswith("https://") or not qr_key:
            raise RuntimeError("Bilibili QR generation returned an invalid payload")
        make_qr(qr_url, error="m").save(str(qr_path), scale=5, border=2)
        _write_json(
            status_path,
            {
                "status": "WAITING_FOR_QR_SCAN",
                "platform": "bilibili",
                "observed_at": _now(),
                "qr_local_path": str(qr_path),
                "qr_in_chat_or_log": False,
            },
        )
        deadline = time.monotonic() + run.timeout_s
        while time.monotonic() < deadline:
            poll_url = (
                "https://passport.bilibili.com/x/passport-login/web/qrcode/poll?"
                + urlencode({"qrcode_key": qr_key})
            )
            poll_payload, _ = _get_json(
                context,
                poll_url,
                headers={"Referer": "https://passport.bilibili.com/login"},
            )
            poll_data = _as_dict(poll_payload.get("data"))
            if poll_payload.get("code") == 0 and poll_data.get("code") == 0:
                identity = _bilibili_identity(context)
                if identity is None:
                    raise RuntimeError("Bilibili QR completed but auth API is not logged in")
                page.goto(
                    run.target_url,
                    wait_until="domcontentloaded",
                    timeout=90_000,
                )
                page.wait_for_timeout(3_000)
                return SessionAuthorization(
                    identity=identity,
                    storage_state=cast(dict[str, Any], context.storage_state()),
                )
            if poll_data.get("code") == 86038:
                raise TimeoutError("Bilibili QR expired before it was scanned")
            time.sleep(2)
        raise TimeoutError("timed out waiting for Bilibili QR scan")
    except Exception:
        if qr_path.exists():
            qr_path.unlink()
        raise
    finally:
        context.close()


def _douyin_login(
    browser: Any,
    run: LoginRun,
    status_path: Path,
    qr_path: Path,
) -> SessionAuthorization:
    from .stage_b2 import _new_context

    context = _new_context(browser)
    page = context.new_page()
    try:
        page.goto(run.target_url, wait_until="domcontentloaded", timeout=90_000)
        page.wait_for_timeout(8_000)
        qr = page.locator("img[aria-label='二维码']").first
        qr.wait_for(state="visible", timeout=30_000)
        qr.screenshot(path=str(qr_path))
        _write_json(
            status_path,
            {
                "status": "WAITING_FOR_QR_SCAN",
                "platform": "douyin",
                "observed_at": _now(),
                "qr_local_path": str(qr_path),
                "qr_in_chat_or_log": False,
            },
        )
        deadline = time.monotonic() + run.timeout_s
        while time.monotonic() < deadline:
            page.wait_for_timeout(2_000)
            identity = _douyin_identity(context, page, run.target_url)
            if identity is not None:
                page.goto(
                    run.target_url,
                    wait_until="domcontentloaded",
                    timeout=90_000,
                )
                page.wait_for_timeout(6_000)
                verified = _douyin_identity(context, page, run.target_url)
                if verified is None:
                    raise RuntimeError(
                        "Douyin session cookie exists but target page is not verified"
                    )
                return SessionAuthorization(
                    identity=verified,
                    storage_state=cast(dict[str, Any], context.storage_state()),
                )
        raise TimeoutError("timed out waiting for Douyin QR scan")
    except Exception:
        if qr_path.exists():
            qr_path.unlink()
        raise
    finally:
        context.close()


def authorize_with_qr(run: LoginRun) -> SessionAuthorization:
    from .stage_b2 import _launch_browser

    run.output_dir.mkdir(parents=True, exist_ok=True)
    status_path = run.output_dir / f"{run.platform.value}-login-status.json"
    qr_path = run.output_dir / f"{run.platform.value}-qr.png"
    _write_json(
        status_path,
        {
            "status": "STARTING",
            "platform": run.platform.value,
            "observed_at": _now(),
            "approval_reference": run.approval_reference,
        },
    )
    with sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        try:
            return (
                _bilibili_login(browser, run, status_path, qr_path)
                if run.platform == Platform.BILIBILI
                else _douyin_login(browser, run, status_path, qr_path)
            )
        finally:
            browser.close()


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}
