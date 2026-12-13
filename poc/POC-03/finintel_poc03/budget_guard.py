from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, NoReturn, cast
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    build_opener,
)
from urllib.request import Request as UrlRequest

from playwright.sync_api import (
    APIRequestContext,
    APIResponse,
    Browser,
    BrowserContext,
    Playwright,
    Request,
    Route,
    WebSocketRoute,
)
from playwright.sync_api import Error as PlaywrightError

DEFAULT_PORTS = {"http": 80, "https": 443}
STATIC_SUFFIXES = (
    ".css",
    ".gif",
    ".ico",
    ".jpeg",
    ".jpg",
    ".js",
    ".json",
    ".png",
    ".svg",
    ".ttf",
    ".webp",
    ".woff",
    ".woff2",
)
CHROMIUM_NETWORK_SAFETY_ARGS = (
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-default-apps",
    "--disable-domain-reliability",
    "--disable-features=NetworkPrediction,Prerender2,SpeculationRulesPrefetch",
    "--disable-preconnect",
    "--disable-sync",
    "--no-first-run",
)


class RequestCategory(StrEnum):
    LOGIN = "login"
    BUSINESS_API = "business_api"
    NAVIGATION = "navigation"
    STATIC_RESOURCE = "static_resource"
    MEDIA = "media"
    UNKNOWN = "unknown"


class DenialReason(StrEnum):
    AUTHORIZATION_NOT_FOUND = "authorization_not_found"
    AUTHORIZATION_NOT_YET_VALID = "authorization_not_yet_valid"
    AUTHORIZATION_EXPIRED = "authorization_expired"
    AUTHORIZATION_REVOKED = "authorization_revoked"
    TARGET_NOT_ALLOWED = "target_not_allowed"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    CATEGORY_NOT_ALLOWED = "category_not_allowed"
    CATEGORY_QUOTA_EXHAUSTED = "category_quota_exhausted"
    TOTAL_QUOTA_EXHAUSTED = "total_quota_exhausted"
    MEDIA_BYTES_EXHAUSTED = "media_bytes_exhausted"
    STORAGE_FAILURE = "storage_failure"
    TRANSPORT_FAILURE = "transport_failure"
    GUARD_CLOSED = "guard_closed"
    UNCONTROLLED_CHANNEL = "uncontrolled_channel"


class BudgetDenied(RuntimeError):
    def __init__(self, reason: DenialReason) -> None:
        super().__init__(reason.value)
        self.reason = reason

    def to_public_dict(self) -> dict[str, str]:
        return {"reason": self.reason.value}


class BudgetStorageError(RuntimeError):
    pass


class BudgetedTransportError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("network request failed")


@dataclass(frozen=True)
class AllowedOrigin:
    scheme: str
    host: str
    port: int

    @classmethod
    def parse(cls, value: str, *, allow_insecure_http_for_test: bool = False) -> AllowedOrigin:
        parsed = urlsplit(value)
        scheme = parsed.scheme.lower()
        if scheme not in DEFAULT_PORTS:
            raise ValueError("origin scheme must be http or https")
        if scheme == "http" and not allow_insecure_http_for_test:
            raise ValueError("http requires an explicit offline-test override")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("origin must not contain userinfo")
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            raise ValueError("origin must contain a host")
        port = parsed.port or DEFAULT_PORTS[scheme]
        return cls(scheme=scheme, host=host, port=port)

    def matches(self, parsed: Any) -> bool:
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port or DEFAULT_PORTS.get(scheme)
        return (scheme, host, port) == (self.scheme, self.host, self.port)

    def to_dict(self) -> dict[str, str | int]:
        return {"scheme": self.scheme, "host": self.host, "port": self.port}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> AllowedOrigin:
        return cls(
            scheme=str(value["scheme"]),
            host=str(value["host"]),
            port=int(value["port"]),
        )


@dataclass(frozen=True)
class BudgetPolicy:
    authorization_id: str
    approval_reference: str
    allowed_origins: tuple[AllowedOrigin, ...]
    login_origins: tuple[AllowedOrigin, ...]
    business_origins: tuple[AllowedOrigin, ...]
    valid_from: float
    valid_until: float
    total_request_limit: int
    business_request_limit: int
    login_request_limit: int
    navigation_request_limit: int
    static_request_limit: int
    media_request_limit: int
    media_byte_limit: int
    allowed_methods: tuple[str, ...] = ("GET", "HEAD")

    def __post_init__(self) -> None:
        if not self.authorization_id.strip():
            raise ValueError("authorization_id is required")
        if not self.approval_reference.strip():
            raise ValueError("approval_reference is required")
        if not self.allowed_origins:
            raise ValueError("at least one allowed origin is required")
        if self.valid_until <= self.valid_from:
            raise ValueError("valid_until must be after valid_from")
        limits = (
            self.total_request_limit,
            self.business_request_limit,
            self.login_request_limit,
            self.navigation_request_limit,
            self.static_request_limit,
            self.media_request_limit,
            self.media_byte_limit,
        )
        if any(value < 0 for value in limits):
            raise ValueError("budget limits must be non-negative")
        allowed = set(self.allowed_origins)
        if not set(self.login_origins).issubset(allowed):
            raise ValueError("login origins must be within allowed origins")
        if not set(self.business_origins).issubset(allowed):
            raise ValueError("business origins must be within allowed origins")
        if not self.allowed_methods:
            raise ValueError("allowed_methods must not be empty")

    def category_limit(self, category: RequestCategory) -> int | None:
        return {
            RequestCategory.BUSINESS_API: self.business_request_limit,
            RequestCategory.LOGIN: self.login_request_limit,
            RequestCategory.NAVIGATION: self.navigation_request_limit,
            RequestCategory.STATIC_RESOURCE: self.static_request_limit,
            RequestCategory.MEDIA: self.media_request_limit,
        }.get(category)


@dataclass(frozen=True)
class RequestIntent:
    method: str
    url: str
    category: RequestCategory


@dataclass(frozen=True)
class BudgetReservation:
    reservation_id: str
    authorization_id: str
    category: RequestCategory
    request_fingerprint: str


@dataclass(frozen=True)
class BudgetedResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes
    redirect_count: int


@dataclass(frozen=True)
class MediaDownloadResult:
    path: Path
    bytes_written: int
    redirect_count: int
    limit_reached: bool


def _normalized_target(url: str) -> tuple[Any, str, str]:
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in DEFAULT_PORTS:
        raise BudgetDenied(DenialReason.TARGET_NOT_ALLOWED)
    if parsed.username is not None or parsed.password is not None:
        raise BudgetDenied(DenialReason.TARGET_NOT_ALLOWED)
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise BudgetDenied(DenialReason.TARGET_NOT_ALLOWED)
    try:
        port = parsed.port or DEFAULT_PORTS[parsed.scheme.lower()]
    except ValueError as exc:
        raise BudgetDenied(DenialReason.TARGET_NOT_ALLOWED) from exc
    fingerprint_input = f"{parsed.scheme.lower()}://{host}:{port}{parsed.path or '/'}"
    fingerprint = hashlib.sha256(fingerprint_input.encode()).hexdigest()
    return parsed, host, fingerprint


def _origin_key(url: str) -> tuple[str, str, int]:
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in DEFAULT_PORTS:
        raise BudgetDenied(DenialReason.TARGET_NOT_ALLOWED)
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise BudgetDenied(DenialReason.TARGET_NOT_ALLOWED)
    try:
        port = parsed.port or DEFAULT_PORTS[parsed.scheme.lower()]
    except ValueError as exc:
        raise BudgetDenied(DenialReason.TARGET_NOT_ALLOWED) from exc
    return parsed.scheme.lower(), host, port


class SQLiteBudgetLedger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            connection = self._connect()
            connection.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS authorizations (
                    authorization_id TEXT PRIMARY KEY,
                    approval_reference TEXT NOT NULL,
                    allowed_origins TEXT NOT NULL,
                    login_origins TEXT NOT NULL,
                    business_origins TEXT NOT NULL,
                    allowed_methods TEXT NOT NULL,
                    valid_from REAL NOT NULL,
                    valid_until REAL NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0,
                    total_request_limit INTEGER NOT NULL,
                    business_request_limit INTEGER NOT NULL,
                    login_request_limit INTEGER NOT NULL,
                    navigation_request_limit INTEGER NOT NULL,
                    static_request_limit INTEGER NOT NULL,
                    media_request_limit INTEGER NOT NULL,
                    media_byte_limit INTEGER NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS usage (
                    authorization_id TEXT PRIMARY KEY
                        REFERENCES authorizations(authorization_id),
                    total_requests INTEGER NOT NULL DEFAULT 0,
                    business_requests INTEGER NOT NULL DEFAULT 0,
                    login_requests INTEGER NOT NULL DEFAULT 0,
                    navigation_requests INTEGER NOT NULL DEFAULT 0,
                    static_requests INTEGER NOT NULL DEFAULT 0,
                    media_requests INTEGER NOT NULL DEFAULT 0,
                    media_bytes INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS reservations (
                    reservation_id TEXT PRIMARY KEY,
                    authorization_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    host TEXT NOT NULL,
                    request_fingerprint TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    authorization_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    host TEXT NOT NULL,
                    request_fingerprint TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS scope_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    authorization_id TEXT NOT NULL,
                    approval_reference TEXT NOT NULL,
                    media_origins TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                """
            )
            connection.close()
            self.path.chmod(0o600)
        except (OSError, sqlite3.Error) as exc:
            raise BudgetStorageError("budget ledger initialization failed") from exc

    def _connect(self) -> sqlite3.Connection:
        try:
            connection = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout=5000")
            connection.execute("PRAGMA foreign_keys=ON")
            return connection
        except sqlite3.Error as exc:
            raise BudgetStorageError("budget ledger unavailable") from exc

    def create_authorization(self, policy: BudgetPolicy, *, now: float) -> None:
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT INTO authorizations (
                    authorization_id, approval_reference, allowed_origins,
                    login_origins, business_origins,
                    allowed_methods, valid_from, valid_until, revoked,
                    total_request_limit, business_request_limit, login_request_limit,
                    navigation_request_limit, static_request_limit, media_request_limit,
                    media_byte_limit, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    policy.authorization_id,
                    policy.approval_reference,
                    json.dumps([item.to_dict() for item in policy.allowed_origins]),
                    json.dumps([item.to_dict() for item in policy.login_origins]),
                    json.dumps([item.to_dict() for item in policy.business_origins]),
                    json.dumps(policy.allowed_methods),
                    policy.valid_from,
                    policy.valid_until,
                    policy.total_request_limit,
                    policy.business_request_limit,
                    policy.login_request_limit,
                    policy.navigation_request_limit,
                    policy.static_request_limit,
                    policy.media_request_limit,
                    policy.media_byte_limit,
                    now,
                ),
            )
            connection.execute(
                "INSERT INTO usage (authorization_id) VALUES (?)",
                (policy.authorization_id,),
            )
            connection.commit()
            connection.close()
        except sqlite3.IntegrityError as exc:
            raise ValueError("authorization already exists") from exc
        except sqlite3.Error as exc:
            raise BudgetStorageError("authorization creation failed") from exc

    def revoke_authorization(self, authorization_id: str) -> None:
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            updated = connection.execute(
                "UPDATE authorizations SET revoked=1 WHERE authorization_id=?",
                (authorization_id,),
            ).rowcount
            connection.commit()
            connection.close()
        except sqlite3.Error as exc:
            raise BudgetStorageError("authorization revocation failed") from exc
        if updated == 0:
            raise ValueError("authorization does not exist")

    def extend_media_scope(
        self,
        authorization_id: str,
        media_origins: tuple[AllowedOrigin, ...],
        *,
        approval_reference: str,
        now: float,
    ) -> dict[str, Any]:
        if not approval_reference.strip():
            raise ValueError("media scope approval_reference is required")
        if not media_origins:
            raise ValueError("at least one media origin is required")
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT a.allowed_origins, a.revoked, a.valid_from, a.valid_until,
                       u.media_bytes
                FROM authorizations a
                JOIN usage u USING (authorization_id)
                WHERE a.authorization_id=?
                """,
                (authorization_id,),
            ).fetchone()
            if row is None:
                connection.rollback()
                connection.close()
                raise ValueError("authorization does not exist")
            if int(row["revoked"]):
                connection.rollback()
                connection.close()
                raise ValueError("authorization is revoked")
            if now < float(row["valid_from"]) or now >= float(row["valid_until"]):
                connection.rollback()
                connection.close()
                raise ValueError("authorization is not active")
            if int(row["media_bytes"]) != 0:
                connection.rollback()
                connection.close()
                raise ValueError("media scope cannot change after media bytes were consumed")
            existing = tuple(
                AllowedOrigin.from_dict(item)
                for item in cast(list[dict[str, Any]], json.loads(str(row["allowed_origins"])))
            )
            merged = {
                (origin.scheme, origin.host, origin.port): origin
                for origin in (*existing, *media_origins)
            }
            merged_origins = tuple(merged[key] for key in sorted(merged))
            encoded = json.dumps([origin.to_dict() for origin in merged_origins])
            connection.execute(
                "UPDATE authorizations SET allowed_origins=? WHERE authorization_id=?",
                (encoded, authorization_id),
            )
            connection.execute(
                """
                INSERT INTO scope_events (
                    authorization_id, approval_reference, media_origins, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    authorization_id,
                    approval_reference,
                    json.dumps([origin.to_dict() for origin in media_origins]),
                    now,
                ),
            )
            connection.commit()
            connection.close()
        except sqlite3.Error as exc:
            raise BudgetStorageError("media scope update failed") from exc
        return {
            "status": "MEDIA_SCOPE_EXTENDED",
            "authorization_id": authorization_id,
            "approval_reference": approval_reference,
            "media_origins": [origin.to_dict() for origin in media_origins],
        }

    def reserve(
        self,
        *,
        authorization_id: str,
        category: RequestCategory,
        method: str,
        host: str,
        request_fingerprint: str,
        now: float,
    ) -> BudgetReservation:
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT a.*, u.total_requests, u.business_requests, u.login_requests,
                       u.navigation_requests, u.static_requests, u.media_requests,
                       u.media_bytes
                FROM authorizations a
                JOIN usage u USING (authorization_id)
                WHERE a.authorization_id=?
                """,
                (authorization_id,),
            ).fetchone()
            reason = self._preflight_reason(
                row,
                category=category,
                method=method,
                now=now,
            )
            if reason is not None:
                connection.execute(
                    """
                    INSERT INTO events (
                        authorization_id, category, host, request_fingerprint,
                        decision, reason, created_at
                    ) VALUES (?, ?, ?, ?, 'DENIED', ?, ?)
                    """,
                    (
                        authorization_id,
                        category.value,
                        host,
                        request_fingerprint,
                        reason.value,
                        now,
                    ),
                )
                connection.commit()
                connection.close()
                raise BudgetDenied(reason)
            reservation_id = str(uuid.uuid4())
            usage_column = self._usage_column(category)
            connection.execute(
                f"""
                UPDATE usage
                SET total_requests=total_requests+1,
                    {usage_column}={usage_column}+1
                WHERE authorization_id=?
                """,
                (authorization_id,),
            )
            connection.execute(
                """
                INSERT INTO reservations (
                    reservation_id, authorization_id, category, host,
                    request_fingerprint, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    reservation_id,
                    authorization_id,
                    category.value,
                    host,
                    request_fingerprint,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO events (
                    authorization_id, category, host, request_fingerprint,
                    decision, reason, created_at
                ) VALUES (?, ?, ?, ?, 'AUTHORIZED', 'reserved', ?)
                """,
                (authorization_id, category.value, host, request_fingerprint, now),
            )
            connection.commit()
            connection.close()
            return BudgetReservation(
                reservation_id=reservation_id,
                authorization_id=authorization_id,
                category=category,
                request_fingerprint=request_fingerprint,
            )
        except BudgetDenied:
            raise
        except sqlite3.Error as exc:
            raise BudgetStorageError("atomic request reservation failed") from exc

    def _preflight_reason(
        self,
        row: sqlite3.Row | None,
        *,
        category: RequestCategory,
        method: str,
        now: float,
    ) -> DenialReason | None:
        if row is None:
            return DenialReason.AUTHORIZATION_NOT_FOUND
        if int(row["revoked"]):
            return DenialReason.AUTHORIZATION_REVOKED
        if now < float(row["valid_from"]):
            return DenialReason.AUTHORIZATION_NOT_YET_VALID
        if now >= float(row["valid_until"]):
            return DenialReason.AUTHORIZATION_EXPIRED
        allowed_methods = cast(list[str], json.loads(str(row["allowed_methods"])))
        if method.upper() not in {item.upper() for item in allowed_methods}:
            return DenialReason.METHOD_NOT_ALLOWED
        if category == RequestCategory.UNKNOWN:
            return DenialReason.CATEGORY_NOT_ALLOWED
        if int(row["total_requests"]) >= int(row["total_request_limit"]):
            return DenialReason.TOTAL_QUOTA_EXHAUSTED
        limit = self._category_limit_from_row(row, category)
        usage = self._category_usage_from_row(row, category)
        if limit is None:
            return DenialReason.CATEGORY_NOT_ALLOWED
        if usage >= limit:
            return DenialReason.CATEGORY_QUOTA_EXHAUSTED
        return None

    def _category_limit_from_row(
        self,
        row: sqlite3.Row,
        category: RequestCategory,
    ) -> int | None:
        return {
            RequestCategory.BUSINESS_API: int(row["business_request_limit"]),
            RequestCategory.LOGIN: int(row["login_request_limit"]),
            RequestCategory.NAVIGATION: int(row["navigation_request_limit"]),
            RequestCategory.STATIC_RESOURCE: int(row["static_request_limit"]),
            RequestCategory.MEDIA: int(row["media_request_limit"]),
        }.get(category)

    def _category_usage_from_row(self, row: sqlite3.Row, category: RequestCategory) -> int:
        return {
            RequestCategory.BUSINESS_API: int(row["business_requests"]),
            RequestCategory.LOGIN: int(row["login_requests"]),
            RequestCategory.NAVIGATION: int(row["navigation_requests"]),
            RequestCategory.STATIC_RESOURCE: int(row["static_requests"]),
            RequestCategory.MEDIA: int(row["media_requests"]),
        }.get(category, 0)

    def _usage_column(self, category: RequestCategory) -> str:
        columns = {
            RequestCategory.BUSINESS_API: "business_requests",
            RequestCategory.LOGIN: "login_requests",
            RequestCategory.NAVIGATION: "navigation_requests",
            RequestCategory.STATIC_RESOURCE: "static_requests",
            RequestCategory.MEDIA: "media_requests",
        }
        try:
            return columns[category]
        except KeyError as exc:
            raise BudgetDenied(DenialReason.CATEGORY_NOT_ALLOWED) from exc

    def reserve_media_bytes(
        self,
        authorization_id: str,
        byte_count: int,
        *,
        now: float,
    ) -> None:
        if byte_count < 0:
            raise ValueError("byte_count must be non-negative")
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT a.revoked, a.valid_from, a.valid_until, a.media_byte_limit,
                       u.media_bytes
                FROM authorizations a JOIN usage u USING (authorization_id)
                WHERE a.authorization_id=?
                """,
                (authorization_id,),
            ).fetchone()
            reason = self._media_byte_denial(row, byte_count, now)
            if reason is not None:
                connection.commit()
                connection.close()
                raise BudgetDenied(reason)
            connection.execute(
                "UPDATE usage SET media_bytes=media_bytes+? WHERE authorization_id=?",
                (byte_count, authorization_id),
            )
            connection.commit()
            connection.close()
        except BudgetDenied:
            raise
        except sqlite3.Error as exc:
            raise BudgetStorageError("media byte reservation failed") from exc

    def release_media_bytes(self, authorization_id: str, byte_count: int) -> None:
        if byte_count < 0:
            raise ValueError("byte_count must be non-negative")
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                UPDATE usage
                SET media_bytes=MAX(0, media_bytes-?)
                WHERE authorization_id=?
                """,
                (byte_count, authorization_id),
            )
            connection.commit()
            connection.close()
        except sqlite3.Error as exc:
            raise BudgetStorageError("media byte release failed") from exc

    def _media_byte_denial(
        self,
        row: sqlite3.Row | None,
        byte_count: int,
        now: float,
    ) -> DenialReason | None:
        if row is None:
            return DenialReason.AUTHORIZATION_NOT_FOUND
        if int(row["revoked"]):
            return DenialReason.AUTHORIZATION_REVOKED
        if now < float(row["valid_from"]):
            return DenialReason.AUTHORIZATION_NOT_YET_VALID
        if now >= float(row["valid_until"]):
            return DenialReason.AUTHORIZATION_EXPIRED
        if int(row["media_bytes"]) + byte_count > int(row["media_byte_limit"]):
            return DenialReason.MEDIA_BYTES_EXHAUSTED
        return None

    def record_denial(
        self,
        *,
        authorization_id: str,
        category: RequestCategory,
        host: str,
        request_fingerprint: str,
        reason: DenialReason,
        now: float,
    ) -> None:
        try:
            connection = self._connect()
            connection.execute(
                """
                INSERT INTO events (
                    authorization_id, category, host, request_fingerprint,
                    decision, reason, created_at
                ) VALUES (?, ?, ?, ?, 'DENIED', ?, ?)
                """,
                (
                    authorization_id,
                    category.value,
                    host,
                    request_fingerprint,
                    reason.value,
                    now,
                ),
            )
            connection.close()
        except sqlite3.Error as exc:
            raise BudgetStorageError("denial audit write failed") from exc

    def policy_origins(
        self,
        authorization_id: str,
    ) -> dict[str, tuple[AllowedOrigin, ...]]:
        try:
            connection = self._connect()
            row = connection.execute(
                """
                SELECT allowed_origins, login_origins, business_origins
                FROM authorizations WHERE authorization_id=?
                """,
                (authorization_id,),
            ).fetchone()
            connection.close()
        except sqlite3.Error as exc:
            raise BudgetStorageError("authorization scope query failed") from exc
        if row is None:
            raise BudgetDenied(DenialReason.AUTHORIZATION_NOT_FOUND)
        return {
            "allowed_origins": tuple(
                AllowedOrigin.from_dict(item)
                for item in cast(list[dict[str, Any]], json.loads(str(row["allowed_origins"])))
            ),
            "login_origins": tuple(
                AllowedOrigin.from_dict(item)
                for item in cast(list[dict[str, Any]], json.loads(str(row["login_origins"])))
            ),
            "business_origins": tuple(
                AllowedOrigin.from_dict(item)
                for item in cast(list[dict[str, Any]], json.loads(str(row["business_origins"])))
            ),
        }

    def snapshot(self, authorization_id: str) -> dict[str, Any]:
        try:
            connection = self._connect()
            row = connection.execute(
                """
                SELECT a.authorization_id, a.approval_reference, a.revoked,
                       a.valid_from, a.valid_until,
                       a.total_request_limit, a.business_request_limit,
                       a.login_request_limit, a.navigation_request_limit,
                       a.static_request_limit, a.media_request_limit,
                       a.media_byte_limit, u.total_requests, u.business_requests,
                       u.login_requests, u.navigation_requests, u.static_requests,
                       u.media_requests, u.media_bytes
                FROM authorizations a
                JOIN usage u USING (authorization_id)
                WHERE a.authorization_id=?
                """,
                (authorization_id,),
            ).fetchone()
            events = connection.execute(
                """
                SELECT category, host, request_fingerprint, decision, reason, created_at
                FROM events
                WHERE authorization_id=?
                ORDER BY event_id DESC
                LIMIT 20
                """,
                (authorization_id,),
            ).fetchall()
            connection.close()
        except sqlite3.Error as exc:
            raise BudgetStorageError("budget evidence export failed") from exc
        if row is None:
            return {"authorization_id": authorization_id, "status": "NOT_FOUND"}
        return {
            "authorization_id": authorization_id,
            "approval_reference": row["approval_reference"],
            "revoked": bool(row["revoked"]),
            "valid_from": row["valid_from"],
            "valid_until": row["valid_until"],
            "limits": {
                "total_requests": row["total_request_limit"],
                "business_requests": row["business_request_limit"],
                "login_requests": row["login_request_limit"],
                "navigation_requests": row["navigation_request_limit"],
                "static_requests": row["static_request_limit"],
                "media_requests": row["media_request_limit"],
                "media_bytes": row["media_byte_limit"],
            },
            "usage": {
                "total_requests": row["total_requests"],
                "business_requests": row["business_requests"],
                "login_requests": row["login_requests"],
                "navigation_requests": row["navigation_requests"],
                "static_requests": row["static_requests"],
                "media_requests": row["media_requests"],
                "media_bytes": row["media_bytes"],
            },
            "events": [dict(event) for event in events],
        }


class RequestBudgetGuard:
    def __init__(
        self,
        ledger: SQLiteBudgetLedger,
        authorization_id: str,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.ledger = ledger
        self.authorization_id = authorization_id
        self.clock = clock
        self.closed_reason: DenialReason | None = None

    def ensure_active(self) -> None:
        snapshot = self.ledger.snapshot(self.authorization_id)
        if snapshot.get("status") == "NOT_FOUND":
            self.closed_reason = DenialReason.AUTHORIZATION_NOT_FOUND
            raise BudgetDenied(DenialReason.AUTHORIZATION_NOT_FOUND)
        now = self.clock()
        reason: DenialReason | None = None
        if bool(snapshot["revoked"]):
            reason = DenialReason.AUTHORIZATION_REVOKED
        elif now < float(snapshot["valid_from"]):
            reason = DenialReason.AUTHORIZATION_NOT_YET_VALID
        elif now >= float(snapshot["valid_until"]):
            reason = DenialReason.AUTHORIZATION_EXPIRED
        if reason is not None:
            self.closed_reason = reason
            raise BudgetDenied(reason)

    def reserve(self, intent: RequestIntent) -> BudgetReservation:
        if self.closed_reason is not None:
            raise BudgetDenied(DenialReason.GUARD_CLOSED)
        try:
            parsed, host, fingerprint = _normalized_target(intent.url)
            category = intent.category
            origin = AllowedOrigin(
                scheme=parsed.scheme.lower(),
                host=(parsed.hostname or "").lower(),
                port=parsed.port or DEFAULT_PORTS[parsed.scheme.lower()],
            )
            policy_row = self._policy_categories()
            allowed_origins = policy_row["allowed_origins"]
            login_origins = policy_row["login_origins"]
            business_origins = policy_row["business_origins"]
            if origin not in allowed_origins:
                self._deny_and_close(
                    category=category,
                    host=host,
                    request_fingerprint=fingerprint,
                    reason=DenialReason.TARGET_NOT_ALLOWED,
                    close=intent.category
                    not in {
                        RequestCategory.STATIC_RESOURCE,
                        RequestCategory.MEDIA,
                        RequestCategory.UNKNOWN,
                    },
                )
            method = intent.method.upper()
            if method == "POST" and not (
                (
                    category == RequestCategory.LOGIN
                    and (parsed.path.startswith("/passport/") or parsed.path.startswith("/login/"))
                )
                or (
                    category == RequestCategory.BUSINESS_API and parsed.path.startswith("/webcast/")
                )
            ):
                self._deny_and_close(
                    category=category,
                    host=host,
                    request_fingerprint=fingerprint,
                    reason=DenialReason.METHOD_NOT_ALLOWED,
                    close=False,
                )
            if category == RequestCategory.LOGIN and origin not in login_origins:
                self._deny_and_close(
                    category=category,
                    host=host,
                    request_fingerprint=fingerprint,
                    reason=DenialReason.CATEGORY_NOT_ALLOWED,
                )
            if category == RequestCategory.BUSINESS_API and origin not in business_origins:
                self._deny_and_close(
                    category=category,
                    host=host,
                    request_fingerprint=fingerprint,
                    reason=DenialReason.CATEGORY_NOT_ALLOWED,
                )
            return self.ledger.reserve(
                authorization_id=self.authorization_id,
                category=category,
                method=intent.method,
                host=host,
                request_fingerprint=fingerprint,
                now=self.clock(),
            )
        except BudgetDenied as exc:
            non_fatal = exc.reason == DenialReason.METHOD_NOT_ALLOWED or (
                intent.category
                in {
                    RequestCategory.STATIC_RESOURCE,
                    RequestCategory.MEDIA,
                    RequestCategory.UNKNOWN,
                }
                and exc.reason
                in {
                    DenialReason.TARGET_NOT_ALLOWED,
                    DenialReason.CATEGORY_NOT_ALLOWED,
                }
            )
            if not non_fatal:
                self.closed_reason = exc.reason
            raise
        except (BudgetStorageError, sqlite3.Error, ValueError, KeyError) as exc:
            self.closed_reason = DenialReason.STORAGE_FAILURE
            raise BudgetDenied(DenialReason.STORAGE_FAILURE) from exc

    @property
    def is_closed(self) -> bool:
        return self.closed_reason is not None

    def check_active(self, *, allow_inflight_after_quota_close: bool = False) -> None:
        if self.closed_reason is not None and not (
            allow_inflight_after_quota_close
            and self.closed_reason
            in {
                DenialReason.TOTAL_QUOTA_EXHAUSTED,
                DenialReason.CATEGORY_QUOTA_EXHAUSTED,
                DenialReason.MEDIA_BYTES_EXHAUSTED,
            }
        ):
            raise BudgetDenied(DenialReason.GUARD_CLOSED)
        snapshot = self.ledger.snapshot(self.authorization_id)
        if snapshot.get("status") == "NOT_FOUND":
            self.close(DenialReason.AUTHORIZATION_NOT_FOUND)
            raise BudgetDenied(DenialReason.AUTHORIZATION_NOT_FOUND)
        now = self.clock()
        reason: DenialReason | None = None
        if bool(snapshot["revoked"]):
            reason = DenialReason.AUTHORIZATION_REVOKED
        elif now < float(snapshot["valid_from"]):
            reason = DenialReason.AUTHORIZATION_NOT_YET_VALID
        elif now >= float(snapshot["valid_until"]):
            reason = DenialReason.AUTHORIZATION_EXPIRED
        if reason is not None:
            self.close(reason)
            raise BudgetDenied(reason)

    def deny_request(
        self,
        *,
        url: str,
        category: RequestCategory,
        reason: DenialReason,
    ) -> NoReturn:
        _, host, fingerprint = _normalized_target(url)
        self._deny_and_close(
            category=category,
            host=host,
            request_fingerprint=fingerprint,
            reason=reason,
        )

    def _policy_categories(
        self,
    ) -> dict[str, tuple[AllowedOrigin, ...]]:
        # The snapshot deliberately omits sensitive URL data; policy origins are
        # internal and read through the ledger's stable policy query.
        return self.ledger.policy_origins(self.authorization_id)

    def _deny_and_close(
        self,
        *,
        category: RequestCategory,
        host: str,
        request_fingerprint: str,
        reason: DenialReason,
        close: bool = True,
    ) -> NoReturn:
        if close:
            self.closed_reason = reason
        self.ledger.record_denial(
            authorization_id=self.authorization_id,
            category=category,
            host=host,
            request_fingerprint=request_fingerprint,
            reason=reason,
            now=self.clock(),
        )
        raise BudgetDenied(reason)

    def reserve_media_bytes(self, byte_count: int) -> None:
        if self.closed_reason is not None:
            raise BudgetDenied(DenialReason.GUARD_CLOSED)
        try:
            self.ledger.reserve_media_bytes(
                self.authorization_id,
                byte_count,
                now=self.clock(),
            )
        except BudgetDenied as exc:
            self.closed_reason = exc.reason
            raise
        except BudgetStorageError as exc:
            self.closed_reason = DenialReason.STORAGE_FAILURE
            raise BudgetDenied(DenialReason.STORAGE_FAILURE) from exc

    def release_media_bytes(self, byte_count: int) -> None:
        self.ledger.release_media_bytes(self.authorization_id, byte_count)

    def revoke(self) -> None:
        self.ledger.revoke_authorization(self.authorization_id)
        self.closed_reason = DenialReason.AUTHORIZATION_REVOKED

    def close(self, reason: DenialReason = DenialReason.GUARD_CLOSED) -> None:
        self.closed_reason = reason

    def close_for_media_limit(self, url: str) -> None:
        _, host, fingerprint = _normalized_target(url)
        self.closed_reason = DenialReason.MEDIA_BYTES_EXHAUSTED
        self.ledger.record_denial(
            authorization_id=self.authorization_id,
            category=RequestCategory.MEDIA,
            host=host,
            request_fingerprint=fingerprint,
            reason=DenialReason.MEDIA_BYTES_EXHAUSTED,
            now=self.clock(),
        )

    def evidence(self) -> dict[str, Any]:
        return self.ledger.snapshot(self.authorization_id)

    def attach_playwright_context(self, context: BrowserContext) -> None:
        context.route("**/*", self._playwright_route)
        context.route_web_socket("**/*", self._playwright_websocket)

    def _playwright_route(self, route: Route) -> None:
        try:
            request = route.request
            category = self._classify_playwright_request(request)
            self.reserve(
                RequestIntent(
                    method=request.method,
                    url=request.url,
                    category=category,
                )
            )
            if category == RequestCategory.MEDIA:
                route.abort("blockedbyclient")
                return
            current_url = request.url
            for redirect_count in range(11):
                if redirect_count:
                    self.reserve(
                        RequestIntent(
                            method=request.method,
                            url=current_url,
                            category=category,
                        )
                    )
                response = route.fetch(
                    url=current_url,
                    max_redirects=0,
                    max_retries=0,
                )
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    response.dispose()
                    if not location or request.method.upper() not in {"GET", "HEAD"}:
                        raise BudgetDenied(DenialReason.UNCONTROLLED_CHANNEL)
                    redirected_url = urljoin(current_url, location)
                    if _origin_key(redirected_url) != _origin_key(current_url):
                        self.deny_request(
                            url=redirected_url,
                            category=category,
                            reason=DenialReason.TARGET_NOT_ALLOWED,
                        )
                    current_url = redirected_url
                    if redirect_count >= 10:
                        raise BudgetDenied(DenialReason.UNCONTROLLED_CHANNEL)
                    continue
                route.fulfill(response=response)
                return
            raise BudgetDenied(DenialReason.UNCONTROLLED_CHANNEL)
        except BudgetDenied:
            route.abort("blockedbyclient")
            return
        except PlaywrightError:
            self.closed_reason = DenialReason.TRANSPORT_FAILURE
            route.abort("blockedbyclient")
            return
        except (BudgetStorageError, ValueError, KeyError):
            self.closed_reason = DenialReason.STORAGE_FAILURE
            route.abort("blockedbyclient")
            return

    def _playwright_websocket(self, route: WebSocketRoute) -> None:
        try:
            parsed, host, fingerprint = _normalized_target(route.url)
            del parsed
            self.ledger.record_denial(
                authorization_id=self.authorization_id,
                category=RequestCategory.UNKNOWN,
                host=host,
                request_fingerprint=fingerprint,
                reason=DenialReason.UNCONTROLLED_CHANNEL,
                now=self.clock(),
            )
        except BudgetDenied:
            pass
        except (BudgetStorageError, ValueError, KeyError):
            self.closed_reason = DenialReason.STORAGE_FAILURE
        route.close(code=1008, reason="blocked by request budget guard")

    def _classify_playwright_request(self, request: Request) -> RequestCategory:
        parsed = urlsplit(request.url)
        origin = AllowedOrigin(
            scheme=parsed.scheme.lower(),
            host=(parsed.hostname or "").lower().rstrip("."),
            port=parsed.port or DEFAULT_PORTS.get(parsed.scheme.lower(), 0),
        )
        policy = self.ledger.policy_origins(self.authorization_id)
        login_origins = policy["login_origins"]
        business_origins = policy["business_origins"]
        resource_type = request.resource_type
        if origin in login_origins and resource_type in {
            "document",
            "xhr",
            "fetch",
            "eventsource",
        }:
            return RequestCategory.LOGIN
        if origin in business_origins and resource_type in {"xhr", "fetch", "eventsource"}:
            return RequestCategory.BUSINESS_API
        if resource_type == "document":
            return RequestCategory.NAVIGATION
        if resource_type in {"script", "stylesheet", "image", "font", "manifest"}:
            return RequestCategory.STATIC_RESOURCE
        path = parsed.path.lower()
        if resource_type == "media" or path.endswith(
            (".flv", ".m3u8", ".m4s", ".mp4", ".mpd", ".ts", ".webm")
        ):
            return RequestCategory.MEDIA
        if path.endswith(STATIC_SUFFIXES):
            return RequestCategory.STATIC_RESOURCE
        if origin in policy["allowed_origins"]:
            return RequestCategory.STATIC_RESOURCE
        return RequestCategory.UNKNOWN


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self,
        req: UrlRequest,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        del req, fp, code, msg, headers, newurl
        return None


def _http_opener() -> Any:
    return build_opener(ProxyHandler({}), _NoRedirect())


class BudgetedHttpClient:
    def __init__(
        self,
        guard: RequestBudgetGuard,
        *,
        timeout_s: float = 20.0,
        max_redirects: int = 5,
        max_response_bytes: int = 8 * 1024 * 1024,
    ) -> None:
        self.guard = guard
        self.timeout_s = timeout_s
        self.max_redirects = max_redirects
        self.max_response_bytes = max_response_bytes

    def get(
        self,
        url: str,
        *,
        category: RequestCategory,
        headers: Mapping[str, str] | None = None,
        attempts: int = 1,
        retry_statuses: tuple[int, ...] = (500, 502, 503, 504),
    ) -> BudgetedResponse:
        if attempts < 1:
            raise ValueError("attempts must be at least one")
        for attempt in range(1, attempts + 1):
            response = self._request_with_redirects(
                url,
                method="GET",
                category=category,
                headers=headers or {},
            )
            if response.status not in retry_statuses or attempt == attempts:
                return response
        raise AssertionError("retry loop exhausted")

    def _request_with_redirects(
        self,
        url: str,
        *,
        method: str,
        category: RequestCategory,
        headers: Mapping[str, str],
    ) -> BudgetedResponse:
        current = url
        for redirect_count in range(self.max_redirects + 1):
            self.guard.reserve(RequestIntent(method=method, url=current, category=category))
            request = UrlRequest(current, headers=dict(headers), method=method)
            try:
                with _http_opener().open(request, timeout=self.timeout_s) as response:
                    status = int(response.status)
                    response_headers = {
                        key.lower(): value for key, value in response.headers.items()
                    }
                    body = self._read_bounded(response)
            except HTTPError as exc:
                status = int(exc.code)
                response_headers = {key.lower(): value for key, value in exc.headers.items()}
                body = self._read_bounded(exc)
            except OSError as exc:
                raise BudgetedTransportError() from exc
            if len(body) > self.max_response_bytes:
                raise ValueError("HTTP response exceeded configured byte limit")
            if status in {301, 302, 303, 307, 308}:
                location = response_headers.get("location")
                if not location:
                    raise ValueError("redirect response omitted Location")
                redirected_url = urljoin(current, location)
                if _origin_key(redirected_url) != _origin_key(current):
                    self.guard.deny_request(
                        url=redirected_url,
                        category=category,
                        reason=DenialReason.TARGET_NOT_ALLOWED,
                    )
                current = redirected_url
                if redirect_count >= self.max_redirects:
                    raise ValueError("redirect limit exceeded")
                continue
            return BudgetedResponse(
                status=status,
                headers=response_headers,
                body=body,
                redirect_count=redirect_count,
            )
        raise AssertionError("redirect loop exhausted")

    def _read_bounded(self, stream: Any) -> bytes:
        chunks: list[bytes] = []
        remaining = self.max_response_bytes + 1
        while remaining > 0:
            self.guard.check_active(allow_inflight_after_quota_close=True)
            chunk = stream.read(min(64 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)


class BudgetedPlaywrightApiClient:
    def __init__(
        self,
        context: APIRequestContext,
        guard: RequestBudgetGuard,
        *,
        max_redirects: int = 5,
        timeout_ms: float = 30_000,
    ) -> None:
        self.context = context
        self.guard = guard
        self.max_redirects = max_redirects
        self.timeout_ms = timeout_ms

    def get(
        self,
        url: str,
        *,
        category: RequestCategory,
        headers: Mapping[str, str] | None = None,
        media_bytes: bool = False,
    ) -> BudgetedResponse:
        current = url
        for redirect_count in range(self.max_redirects + 1):
            self.guard.reserve(
                RequestIntent(
                    method="GET",
                    url=current,
                    category=category,
                )
            )
            try:
                response = self.context.get(
                    current,
                    headers=dict(headers or {}),
                    max_redirects=0,
                    max_retries=0,
                    timeout=self.timeout_ms,
                )
            except PlaywrightError as exc:
                raise BudgetedTransportError() from exc
            status = response.status
            if status in {301, 302, 303, 307, 308}:
                location = response.headers.get("location")
                response.dispose()
                if not location:
                    raise ValueError("redirect response omitted Location")
                redirected_url = urljoin(current, location)
                if _origin_key(redirected_url) != _origin_key(current):
                    self.guard.deny_request(
                        url=redirected_url,
                        category=category,
                        reason=DenialReason.TARGET_NOT_ALLOWED,
                    )
                current = redirected_url
                if redirect_count >= self.max_redirects:
                    raise ValueError("redirect limit exceeded")
                continue
            response_headers = {key.lower(): value for key, value in response.headers.items()}
            body = (
                self._read_body(response, media_bytes=media_bytes)
                if 200 <= status < 300
                else response.body()
            )
            if not 200 <= status < 300:
                response.dispose()
            return BudgetedResponse(
                status=status,
                headers=response_headers,
                body=body,
                redirect_count=redirect_count,
            )
        raise AssertionError("redirect loop exhausted")

    def get_bytes(
        self,
        url: str,
        *,
        category: RequestCategory,
        headers: Mapping[str, str] | None = None,
        media_bytes: bool = False,
    ) -> tuple[bytes, int]:
        response = self.get(
            url,
            category=category,
            headers=headers,
            media_bytes=media_bytes,
        )
        if not 200 <= response.status < 300:
            raise ValueError(f"request failed with status {response.status}")
        return response.body, response.redirect_count

    def get_json(
        self,
        url: str,
        *,
        category: RequestCategory,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[dict[str, Any], int]:
        body, redirects = self.get_bytes(
            url,
            category=category,
            headers=headers,
        )
        decoded = json.loads(body)
        if not isinstance(decoded, dict):
            raise ValueError("JSON response must be an object")
        return cast(dict[str, Any], decoded), redirects

    def _read_body(self, response: APIResponse, *, media_bytes: bool) -> bytes:
        if not media_bytes:
            body = response.body()
            response.dispose()
            return body
        snapshot = self.guard.evidence()
        usage = cast(dict[str, int], snapshot["usage"])
        limits = cast(dict[str, int], snapshot["limits"])
        remaining = int(limits["media_bytes"]) - int(usage["media_bytes"])
        length_header = response.headers.get("content-length")
        if length_header is None:
            response.dispose()
            self.guard.close_for_media_limit(
                str(response.url),
            )
            raise BudgetDenied(DenialReason.MEDIA_BYTES_EXHAUSTED)
        content_length = int(length_header)
        if content_length > remaining:
            response.dispose()
            self.guard.close_for_media_limit(str(response.url))
            raise BudgetDenied(DenialReason.MEDIA_BYTES_EXHAUSTED)
        self.guard.reserve_media_bytes(content_length)
        body = response.body()
        response.dispose()
        self.guard.release_media_bytes(content_length - len(body))
        return body


class BudgetedMediaDownloader:
    def __init__(
        self,
        guard: RequestBudgetGuard,
        *,
        timeout_s: float = 60.0,
        max_redirects: int = 5,
        chunk_bytes: int = 8192,
    ) -> None:
        self.guard = guard
        self.timeout_s = timeout_s
        self.max_redirects = max_redirects
        self.chunk_bytes = chunk_bytes

    def download(
        self,
        url: str,
        destination: Path,
        *,
        headers: Mapping[str, str] | None = None,
        byte_range: tuple[int, int] | None = None,
    ) -> MediaDownloadResult:
        request_headers = dict(headers or {})
        if byte_range is not None:
            start, end = byte_range
            if start < 0 or end < start:
                raise ValueError("invalid byte range")
            request_headers["Range"] = f"bytes={start}-{end}"
        current = url
        for redirect_count in range(self.max_redirects + 1):
            self.guard.reserve(
                RequestIntent(
                    method="GET",
                    url=current,
                    category=RequestCategory.MEDIA,
                )
            )
            request = UrlRequest(current, headers=request_headers, method="GET")
            try:
                response = _http_opener().open(request, timeout=self.timeout_s)
            except HTTPError as exc:
                if exc.code in {301, 302, 303, 307, 308}:
                    location = exc.headers.get("Location")
                    if not location:
                        raise ValueError("media redirect omitted Location") from exc
                    redirected_url = urljoin(current, location)
                    if _origin_key(redirected_url) != _origin_key(current):
                        self.guard.deny_request(
                            url=redirected_url,
                            category=RequestCategory.MEDIA,
                            reason=DenialReason.TARGET_NOT_ALLOWED,
                        )
                    current = redirected_url
                    if redirect_count >= self.max_redirects:
                        raise ValueError("media redirect limit exceeded") from exc
                    continue
                raise ValueError(f"media request failed with status {exc.code}") from exc
            except OSError as exc:
                raise BudgetedTransportError() from exc
            with response:
                status = int(response.status)
                if status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    if not location:
                        raise ValueError("media redirect omitted Location")
                    redirected_url = urljoin(current, location)
                    if _origin_key(redirected_url) != _origin_key(current):
                        self.guard.deny_request(
                            url=redirected_url,
                            category=RequestCategory.MEDIA,
                            reason=DenialReason.TARGET_NOT_ALLOWED,
                        )
                    current = redirected_url
                    if redirect_count >= self.max_redirects:
                        raise ValueError("media redirect limit exceeded")
                    continue
                if not 200 <= status < 300:
                    raise ValueError(f"media request failed with status {status}")
                return self._stream_response(
                    response,
                    destination=destination,
                    redirect_count=redirect_count,
                )
        raise AssertionError("media redirect loop exhausted")

    def _stream_response(
        self,
        response: Any,
        *,
        destination: Path,
        redirect_count: int,
    ) -> MediaDownloadResult:
        destination.parent.mkdir(parents=True, exist_ok=True)
        snapshot = self.guard.evidence()
        usage = cast(dict[str, int], snapshot["usage"])
        limits = cast(dict[str, int], snapshot["limits"])
        remaining = int(limits["media_bytes"]) - int(usage["media_bytes"])
        content_length_header = response.headers.get("Content-Length")
        if content_length_header is not None:
            content_length = int(content_length_header)
            if content_length > remaining:
                self.guard.close_for_media_limit(str(response.url))
                raise BudgetDenied(DenialReason.MEDIA_BYTES_EXHAUSTED)
            self.guard.reserve_media_bytes(content_length)
            bytes_written = 0
            reserved_remaining = content_length
            with destination.open("wb") as handle:
                while reserved_remaining > 0:
                    try:
                        self.guard.check_active(allow_inflight_after_quota_close=True)
                    except BudgetDenied:
                        self.guard.release_media_bytes(reserved_remaining)
                        raise
                    chunk = response.read(min(self.chunk_bytes, reserved_remaining))
                    if not chunk:
                        self.guard.release_media_bytes(reserved_remaining)
                        break
                    handle.write(chunk)
                    handle.flush()
                    bytes_written += len(chunk)
                    reserved_remaining -= len(chunk)
            snapshot = self.guard.evidence()
            usage = cast(dict[str, int], snapshot["usage"])
            limits = cast(dict[str, int], snapshot["limits"])
            return MediaDownloadResult(
                path=destination,
                bytes_written=bytes_written,
                redirect_count=redirect_count,
                limit_reached=int(usage["media_bytes"]) == int(limits["media_bytes"]),
            )
        bytes_written = 0
        with destination.open("wb") as handle:
            while remaining > 0:
                self.guard.check_active(allow_inflight_after_quota_close=True)
                reserve_size = min(self.chunk_bytes, remaining)
                self.guard.reserve_media_bytes(reserve_size)
                chunk = response.read(reserve_size)
                if not chunk:
                    self.guard.release_media_bytes(reserve_size)
                    break
                self.guard.release_media_bytes(reserve_size - len(chunk))
                handle.write(chunk)
                handle.flush()
                bytes_written += len(chunk)
                remaining -= len(chunk)
        limit_reached = remaining == 0
        if limit_reached:
            self.guard.close_for_media_limit(str(response.url))
        return MediaDownloadResult(
            path=destination,
            bytes_written=bytes_written,
            redirect_count=redirect_count,
            limit_reached=limit_reached,
        )


def guarded_browser_context(
    browser: Browser,
    guard: RequestBudgetGuard,
    *,
    storage_state: Any = None,
    **options: Any,
) -> BrowserContext:
    context = browser.new_context(
        service_workers="block",
        accept_downloads=False,
        storage_state=storage_state,
        **options,
    )
    context.add_init_script(
        """
        (() => {
          try {
            Object.defineProperty(Navigator.prototype, 'serviceWorker', {
              configurable: false,
              get: () => undefined,
            });
          } catch {
            // The context-level serviceWorkers=block remains active.
          }
          for (const name of ['Worker', 'SharedWorker', 'WebTransport', 'RTCPeerConnection']) {
            try {
              Object.defineProperty(window, name, {
                configurable: false,
                value: undefined,
              });
            } catch {}
          }
          try {
            Object.defineProperty(Navigator.prototype, 'sendBeacon', {
              configurable: false,
              value: () => false,
            });
          } catch {}
        })();
        """
    )
    guard.attach_playwright_context(context)
    return context


def guarded_browser_launch(playwright: Playwright, *, headless: bool = True) -> Browser:
    return playwright.chromium.launch(
        headless=headless,
        args=list(CHROMIUM_NETWORK_SAFETY_ARGS),
    )
