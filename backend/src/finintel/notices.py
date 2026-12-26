"""ADR-300 仅从完整的业务巡检范围同步站内通知。事务由调用方提交。"""

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import Notification, NotificationEvidence, Setting
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic

Target = Literal["auth", "monitors", "live", "task", "billing", "system"]
HEARTBEAT_KEY = "notifications.inspection.v1"
_UNSAFE = re.compile(
    r"[\x00-\x1f]|://|(?:cookie|authorization|sessionid|api[_ -]?key|token|signature)\s*[:=]"
    r"|bearer\s+|sk-[a-zA-Z0-9_-]{12,}",
    re.I,
)


@dataclass(frozen=True, slots=True)
class Signal:
    """key 标识同一异常，evidence 标识一次证据。文案仅允许内部生成的脱敏摘要。"""

    key: str
    reason: str
    severity: Literal["warning", "critical"]
    title: str
    body: str
    target: Target
    object_id: UUID | None = None
    platform: str | None = None
    evidence: str = ""
    continuous: bool = False  # 同一中断延续，换代或兼容旧观察不构成新的发生次数。

    def __post_init__(self) -> None:
        if (
            not self.key
            or len(self.key) > 512
            or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", self.reason)
            or self.platform not in (None, "douyin", "bilibili")
            or self.target not in ("auth", "monitors", "live", "task", "billing", "system")
            or self.severity not in ("warning", "critical")
            or not 0 < len(self.title) <= 200
            or not 0 < len(self.body) <= 2000
            or any(_UNSAFE.search(value) for value in (self.key, self.title, self.body))
        ):
            raise ValueError("通知字段无效或包含敏感信息")


async def notify_change(db: AsyncSession, item: Notification, *, created: bool = False) -> None:
    await DomainEventWriter().append(
        db,
        topic=EventTopic.NOTIFICATION_CREATED if created else EventTopic.NOTIFICATION_UPDATED,
        object_id=item.id,
        payload={"resource_id": item.id, "revision": item.revision},
    )


async def _locked_heartbeat(db: AsyncSession) -> Setting:
    await db.execute(insert(Setting).values(key=HEARTBEAT_KEY, value={}).on_conflict_do_nothing())
    return (
        await db.scalars(
            select(Setting)
            .where(Setting.key == HEARTBEAT_KEY)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()


async def mark_inspection_failed(db: AsyncSession, observed_at: datetime) -> None:
    """完整巡检回滚后单独标记未知。过时的失败不得覆盖新的成功。"""
    if observed_at.utcoffset() is None:
        raise ValueError("巡检时间必须包含时区")
    row = await _locked_heartbeat(db)
    for field in ("checked_at", "failed_at"):
        stamp = row.value.get(field)
        if stamp and datetime.fromisoformat(stamp) >= observed_at:
            return
    row.value = {**row.value, "failed_at": observed_at.astimezone(UTC).isoformat()}
    row.updated_at = func.clock_timestamp()
    await db.flush()


async def _watermarks(
    db: AsyncSession, observed_at: datetime, prefix: str | None, *, partial: bool
) -> tuple[str, ...] | None:
    """锁定水位。较晚抵达的全局快照仍可更新其他范围，不覆盖已处理的局部快照。"""
    row = await _locked_heartbeat(db)
    checked = row.value.get("partial_at") or row.value.get("checked_at")
    if checked and datetime.fromisoformat(checked) >= observed_at:
        return None
    scopes = {
        key: datetime.fromisoformat(stamp) for key, stamp in row.value.get("scopes", {}).items()
    }
    if prefix and any(prefix.startswith(k) and t >= observed_at for k, t in scopes.items()):
        return None
    newer = {k: t.isoformat() for k, t in scopes.items() if t >= observed_at}
    if prefix:
        remaining = {k: t.isoformat() for k, t in scopes.items() if not k.startswith(prefix)}
        row.value = {
            **row.value,
            "scopes": {**remaining, **newer, prefix: observed_at.isoformat()},
        }
    else:
        failed = row.value.get("failed_at")
        later_failure = bool(failed and datetime.fromisoformat(failed) > observed_at)
        if partial:
            # 仅部分来源可核验时保留最近完整巡检时间，独立水位防止旧快照回写。
            row.value = {
                **row.value,
                "partial_at": observed_at.isoformat(),
                "failed_at": failed if later_failure else observed_at.isoformat(),
                "scopes": newer,
            }
        else:
            row.value = {
                "checked_at": observed_at.isoformat(),
                "scopes": newer,
                **({"failed_at": failed} if later_failure else {}),
            }
    row.updated_at = func.clock_timestamp()
    return tuple(newer)


async def sync_notices(
    db: AsyncSession,
    signals: list[Signal],
    observed_at: datetime,
    *,
    prefix: str | None = None,
    unverified_prefixes: tuple[str, ...] = (),
    resolutions: Mapping[str, str] | None = None,
) -> None:
    """缺失证据的范围不能推断恢复。局部或不完整巡检都不推进整体核验时间。"""
    if observed_at.utcoffset() is None:
        raise ValueError("巡检时间必须包含时区")
    observed_at = observed_at.astimezone(UTC)
    if prefix is not None and (not prefix or len(prefix) > 128 or _UNSAFE.search(prefix)):
        raise ValueError("巡检范围无效")
    scope = prefix or ""
    skip = await _watermarks(db, observed_at, prefix, partial=bool(unverified_prefixes))
    if skip is None:
        return

    active = select(Notification).where(
        Notification.incident_key.is_not(None), Notification.resolved_at.is_(None)
    )
    if prefix:
        active = active.where(Notification.incident_key.startswith(prefix, autoescape=True))
    rows = await db.scalars(
        active.order_by(Notification.id).with_for_update().execution_options(populate_existing=True)
    )
    current = {
        row.incident_key: row
        for row in rows
        if row.incident_key and not row.incident_key.startswith(skip)
    }

    groups: dict[str, dict[str, Signal]] = {}
    for signal in signals:
        if signal.key.startswith(scope) and not signal.key.startswith(skip):
            group = groups.setdefault(signal.key, {})
            if signal.continuous and signal.key in current:
                continue
            digest = hashlib.sha256(signal.evidence.encode()).hexdigest()
            group.setdefault(digest, signal)

    # 先完成所有业务行锁、去重和更新，再按提交顺序写 SSE。证据和原始键不进入事件。
    changed: list[tuple[Notification, bool]] = []
    created_ids: set[UUID] = set()
    pending: list[tuple[UUID, str]] = []
    for key, group in groups.items():
        if key not in current:
            first = next(iter(group.values()))
            identifier = uuid4()
            created_ids.add(identifier)
            row = Notification(
                id=identifier,
                dedup_key=f"inspection:{identifier}",
                incident_key=key,
                title=first.title,
                body=first.body,
                reason=first.reason,
                severity=first.severity,
                target=first.target,
                object_id=first.object_id,
                platform=first.platform,
                created_at=observed_at,
                changed_at=observed_at,
                last_seen_at=observed_at,
                occurrences=1,
                revision=1,
            )
            current[key] = row
            db.add(row)
        pending.extend((current[key].id, digest) for digest in group)
    await db.flush()
    novel: set[tuple[UUID, str]] = set()
    for entries in batched(pending, 500):
        inserted = await db.execute(
            insert(NotificationEvidence)
            .values(
                [{"notification_id": uid, "evidence_digest": digest} for uid, digest in entries]
            )
            .on_conflict_do_nothing()
            .returning(NotificationEvidence.notification_id, NotificationEvidence.evidence_digest)
        )
        novel.update((uid, digest) for uid, digest in inserted)
    for key, item in current.items():
        if key not in groups:
            if key.startswith(unverified_prefixes):
                continue
            item.resolved_at = observed_at
            item.resolution = (resolutions or {}).get(key, "最新核验中已不再满足此项提醒条件。")
        else:
            fresh = [s for digest, s in groups[key].items() if (item.id, digest) in novel]
            if not fresh:
                continue
            latest = fresh[-1]
            item.title, item.body, item.severity = latest.title, latest.body, latest.severity
            item.target, item.reason = latest.target, latest.reason
            item.object_id, item.platform = latest.object_id, latest.platform
            item.last_seen_at = observed_at
            if item.id in created_ids:
                item.occurrences = len(fresh)
                changed.append((item, True))
                continue
            item.occurrences += len(fresh)
        item.changed_at = observed_at
        item.revision += 1
        changed.append((item, False))

    await db.flush()
    for item, created in changed:
        await notify_change(db, item, created=created)
