"""直播巡检只读业务事实。跨轮等待由独立观察行保存，不修改监控游标和录制。"""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, case, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.live_poll import probe_started_after
from finintel.db.models import (
    Creator,
    LiveSession,
    MonitorCursor,
    NoticeObservation,
    PlatformAccount,
    PlatformCredential,
    RecordingLease,
    RecordingRun,
)
from finintel.live_read import _input_stalled
from finintel.notices import Signal

FRESH = timedelta(seconds=75)
MISSING = timedelta(seconds=60)
PLATFORMS = {"douyin": "抖音", "bilibili": "B 站"}
COLLECTOR = "live:collector"
HANDOFF = "live:handoff"
WATCH = "live:account:"
VERIFY = "auth:douyin:verify"


def stamp(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo is not None:
            return parsed
    return None


@dataclass(frozen=True)
class Watch:
    account: UUID
    name: str
    platform: str
    revision: int
    cursor: MonitorCursor | None
    since: datetime

    @property
    def info(self) -> dict[str, Any]:
        return self.cursor.cursor_data if self.cursor else {}

    def fresh(self, now: datetime) -> bool:
        c = self.cursor
        return bool(
            c
            and c.last_success_at
            and now - FRESH <= c.last_success_at <= now
            and c.state in {"LIVE", "OFFLINE"}
            and self.info.get("reason") is None
        )


def verification(status: str, opened: datetime, evidence: str, affected: int) -> Signal:
    title, body = {
        "pending": ("抖音需要本人验证", "请打开平台授权，完成本次安全验证。"),
        "claimed": ("抖音验证已领取", "验证窗口已连接，仍需本人完成验证。"),
        "checking": ("正在复核抖音验证结果", "等待授权和直播监控恢复。"),
        "incomplete": ("抖音本人验证未完成", "请在平台授权中重新检查连接。"),
    }[status]
    if affected:
        body += f"当前有 {affected} 个账号的检测暂停。"
    return Signal(
        key=VERIFY,
        reason="AUTH_VERIFY",
        severity="critical",
        title=title,
        body=body,
        target="auth",
        platform="douyin",
        evidence=f"{opened.isoformat()}:{status}:{evidence}:{affected}",
    )


def _auth_signal(
    platform: str,
    accounts: list[Watch],
    state: str | None,
    checked: datetime | None,
    handoff: dict[str, Any],
    now: datetime,
) -> Signal | None:
    blocked = [
        w
        for w in accounts
        if w.info.get("reason") == "AUTH"
        or w.info.get("diagnostic")
        in {"SESSION_VERIFY", "SESSION_PERMISSION_DENIED", "AUTH_BLOCKED"}
    ]
    name = PLATFORMS[platform]
    invalid = state in {"EXPIRED", "UNREADABLE", "REVOKED"} or (state is None and accounts)
    if invalid and not (platform == "douyin" and handoff):
        return Signal(
            key=f"auth:{platform}:invalid",
            reason="AUTH_INVALID",
            severity="critical",
            title=f"{name}授权不可用",
            body=f"请检查平台授权，已启用监控的账号共 {len(accounts)} 个。",
            target="auth",
            platform=platform,
            evidence=f"{state}:{checked}:{len(accounts)}",
        )
    if platform == "douyin":
        opened = stamp(handoff.get("opened"))
        if opened is not None:
            phase = handoff["phase"]
            # 成功领取和验证层消失都不能代替成功身份复核或下一次有效观测。
            waiting = [
                w
                for w in accounts
                if [str(w.account), w.revision] in handoff["scope"]
                and not (w.fresh(now) and w.cursor and probe_started_after(w.cursor, opened))
            ]
            verified = state == "VALID" and checked is not None and checked > opened
            if not handoff["identity"] and state == "VALID" and not waiting:
                verified = True
            if now >= opened + FRESH and phase in {"pending", "claimed"}:
                phase = "incomplete"
            if phase in {"pending", "claimed"} or not verified or waiting or blocked:
                return verification(phase, opened, handoff["event"], len(blocked))
        for w in blocked:
            if w.info.get("diagnostic") == "SESSION_VERIFY":
                return verification(
                    "incomplete", stamp(w.info.get("checked")) or w.since, "cursor", len(blocked)
                )
    if blocked:
        return Signal(
            key=f"auth:{platform}:blocked",
            reason="AUTH_INVALID",
            severity="critical",
            title=f"{name}身份检查阻断监控",
            body="请核对平台授权，等待同一绑定重新检测。",
            target="auth",
            platform=platform,
            evidence=f"{len(blocked)}:{checked}",
        )
    return None


def monitor_signals(
    watches: list[Watch],
    credentials: Mapping[str, tuple[str, datetime | None]],
    handoff: dict[str, Any],
    now: datetime,
) -> list[Signal]:
    grouped: dict[str, list[Watch]] = defaultdict(list)
    for w in watches:
        grouped[w.platform].append(w)
    result = []
    for platform, name in PLATFORMS.items():
        accounts = grouped[platform]
        state, checked = credentials.get(platform, (None, None))
        alert = _auth_signal(platform, accounts, state, checked, handoff, now)
        if alert:
            result.append(alert)
        platform_blocked = bool(
            alert
            and (
                alert.reason == "AUTH_INVALID"
                or any(w.info.get("diagnostic") == "SESSION_VERIFY" for w in accounts)
            )
        )
        # 与 LivePoll.tick 的平台级门禁保持一致。房间拒绝不随身份复核关闭。
        limited = [
            w
            for w in accounts
            if w.info.get("reason") == "LIMITED"
            and w.cursor
            and w.cursor.next_poll_at
            and w.cursor.next_poll_at > now
        ]
        paused = [
            w
            for w in accounts
            if w.info.get("reason") == "VERIFY" and w.info.get("diagnostic") != "SESSION_VERIFY"
        ]
        for sources in (limited, paused):
            if not sources:
                continue
            platform_blocked = True
            cooling = sources is limited
            reason = "MONITOR_LIMITED" if cooling else "MONITOR_PAUSED"
            detail = "平台限频，等待冷却结束。" if cooling else "房间需要验证，请检查监控状态。"
            result.append(
                Signal(
                    key=f"monitor:{platform}:{reason}",
                    reason=reason,
                    severity="warning" if cooling else "critical",
                    title=f"{name}直播检测暂停",
                    body=f"{detail}涉及 {len(accounts)} 个账号。",
                    target="monitors",
                    platform=platform,
                    evidence=":".join(
                        f"{w.account}/{w.revision}/{w.info.get('checked')}" for w in sources
                    )
                    + f":{len(accounts)}",
                )
            )
        for w in accounts:
            if w.fresh(now):
                continue
            c = w.cursor
            last = c.last_success_at if c and c.last_success_at else w.since
            why = w.info.get("reason")
            if platform_blocked and (
                why not in {"BINDING", "PAUSED"}
                or w.info.get("diagnostic") == "SESSION_PERMISSION_DENIED"
            ):
                continue
            if why in {"BINDING", "PAUSED"}:
                reason, body = "MONITOR_PAUSED", "请检查房间绑定或访问权限。"
            elif now - last <= FRESH:
                continue
            elif (
                why in {"ERROR", "LIMITED"}
                and c
                and c.next_poll_at
                and c.next_poll_at >= now - FRESH
            ):
                reason, body = "MONITOR_FAILED", "最近 75 秒没有有效观测，系统仍在尝试检测。"
            else:
                reason, body = "MONITOR_STALE", "直播检测未按时更新，当前开播状态未知。"
            result.append(
                Signal(
                    key=f"monitor:{w.account}:{w.revision}:{reason}",
                    reason=reason,
                    severity="warning" if reason == "MONITOR_FAILED" else "critical",
                    title=f"{name} · {w.name}的直播监控异常",
                    body=body,
                    target="monitors",
                    object_id=w.account,
                    platform=platform,
                    evidence=str(w.info.get("checked") or w.since),
                )
            )
    return result


def recording_signals(
    w: Watch,
    live: LiveSession,
    run: RecordingRun | None,
    lease: RecordingLease | None,
    stalled: bool,
    memory: dict[str, Any],
    now: datetime,
) -> list[Signal]:
    """同场换线、换运行不重置等待。手停、疑似下播和未确认的 EOF 均不推断漏录。"""
    result = []

    def alert(reason: str, title: str, body: str, evidence: str) -> Signal:
        return Signal(
            key=f"recording:{live.id}:{reason}",
            reason=reason,
            severity="critical",
            title=f"{w.name} · {title}",
            body=body,
            target="live",
            object_id=live.id,
            platform=w.platform,
            evidence=evidence,
        )

    info = run.process_info if run else {}
    previous = stamp(memory.pop("missing_since", None))
    reported = memory.pop("reported", False)
    if memory.get("session") != str(live.id):
        previous = None
    memory["session"] = str(live.id)
    if (
        live.state != "ACTIVE"
        or live.ended_at
        or info.get("manual_stop")
        or info.get("stop_reason") == "MANUAL"
    ):
        return []
    if run and run.ended_at is None:
        if run.state in {"STOPPING", "FINALIZING"}:
            return []
        if not (
            lease
            and lease.account_id == w.account
            and lease.session_id == live.id
            and lease.owner_id == str(run.id)
            and lease.fence == run.fence
            and lease.expires_at > now
        ):
            result.append(
                alert(
                    "RECORDING_LEASE",
                    "录制租约失效",
                    "当前录制没有匹配的有效租约，请查看录制诊断。",
                    str(run.id),
                )
            )
        if stalled:
            result.append(
                alert(
                    "RECORDING_STALLED",
                    "媒体输入停滞",
                    "录制器未收到新媒体，请查看接收进度。",
                    str(info.get("media_stall_at")),
                )
            )
        received = any(
            received_at is not None and run.started_at <= received_at <= now
            for received_at in (
                stamp(info.get(k))
                for k in (
                    "input_first_media_at",
                    "input_last_media_at",
                    "stream_first_media_after_reconnect_at",
                )
            )
        )
        if stalled or received:
            return result
    cursor = w.cursor
    confirmed = bool(
        live.platform_state == "LIVE"
        and cursor
        and w.fresh(now)
        and cursor.state == "LIVE"
        and w.info.get("session_id") == str(live.id)
        and w.info.get("provider_room_id") == live.external_session_key
    )
    if not confirmed:
        if not previous or (cursor and w.fresh(now)):
            return result
        memory["missing_since"] = previous.isoformat()
        if not reported:
            return result
    if (
        run
        and run.ended_at
        and info.get("stop_reason") == "STREAM_ENDED"
        and (not cursor or not probe_started_after(cursor, run.ended_at))
    ):
        return result
    since = previous or now
    memory["missing_since"] = since.isoformat()
    if now - since >= MISSING:
        memory["reported"] = True
        result.append(
            alert(
                "RECORDING_MISSING",
                "已开播但未收到媒体",
                "自动录制已等待至少 60 秒，请检查启动和续录状态。",
                since.isoformat(),
            )
        )
    return result


def _label(name: str, account: UUID) -> str:
    # 不允许用户输入的长串、控制字符或地址污染通知或阻塞整轮巡检。
    import re

    if "bearer" not in name.casefold() and re.fullmatch(r"[\w\u3400-\u9fff· .（）()]{1,48}", name):
        return name
    return f"账号 {str(account)[:8]}"


async def _recordings(
    db: AsyncSession, accounts: dict[UUID, Watch], memory: dict[UUID, dict[str, Any]], now: datetime
) -> list[Signal]:
    latest = (
        select(RecordingRun.id)
        .where(RecordingRun.session_id == LiveSession.id)
        .order_by(RecordingRun.run_no.desc())
        .limit(1)
        .correlate(LiveSession)
        .scalar_subquery()
    )
    rows = await db.execute(
        select(LiveSession, RecordingRun, RecordingLease, _input_stalled())
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .outerjoin(RecordingRun, RecordingRun.id == latest)
        .outerjoin(RecordingLease, RecordingLease.account_id == LiveSession.account_id)
        .where(
            LiveSession.account_id.in_(accounts.keys()),
            PlatformAccount.room_binding_state == "VERIFIED",
            LiveSession.room_id
            == case(
                (PlatformAccount.platform == "douyin", PlatformAccount.web_rid),
                else_=PlatformAccount.room_id,
            ),
            LiveSession.ended_at.is_(None),
            LiveSession.state == "ACTIVE",
        )
    )
    result = []
    active = set()
    for live, run, lease, stalled in rows:
        active.add(live.account_id)
        result.extend(
            recording_signals(
                accounts[live.account_id],
                live,
                run,
                lease,
                bool(stalled),
                memory[live.account_id],
                now,
            )
        )
    for key in accounts.keys() - active:
        memory[key].pop("session", None)
        memory[key].pop("missing_since", None)
    return result


async def live_signals(db: AsyncSession, now: datetime) -> list[Signal]:
    """只消费采集器登记的能力；Scheduler 自己的运行模式不代表是否要开录。"""
    collector = await db.get(NoticeObservation, COLLECTOR)
    if not collector:
        if await db.scalar(
            select(NoticeObservation.key)
            .where((NoticeObservation.key == HANDOFF) | NoticeObservation.key.startswith(WATCH))
            .limit(1)
        ):
            raise RuntimeError("采集器登记缺失")
        return []
    result = []
    if now - collector.observed_at > timedelta(seconds=90):
        result.append(
            Signal(
                key="monitor:collector",
                reason="MONITOR_STALE",
                severity="critical",
                title="采集器业务状态未更新",
                body="超过 90 秒未收到运行状态，请检查采集器和监控进度。",
                target="monitors",
                evidence=collector.observed_at.isoformat(),
            )
        )
    records = await db.execute(
        select(
            PlatformCredential.platform, PlatformCredential.state, PlatformCredential.checked_at
        ).where(PlatformCredential.revoked_at.is_(None))
    )
    credentials = {p: (s, t) for p, s, t in records}
    prior = {
        item.key: item
        for item in await db.scalars(
            select(NoticeObservation).where(NoticeObservation.key.startswith(WATCH))
        )
    }
    all_watches: list[Watch] = []
    after = None
    while True:
        q = (
            select(
                PlatformAccount.id,
                Creator.name,
                PlatformAccount.platform,
                PlatformAccount.room_binding_revision,
                MonitorCursor,
            )
            .join(Creator, Creator.id == PlatformAccount.creator_id)
            .outerjoin(
                MonitorCursor,
                and_(MonitorCursor.account_id == PlatformAccount.id, MonitorCursor.kind == "live"),
            )
            .where(
                PlatformAccount.live_enabled,
                PlatformAccount.archived_at.is_(None),
                Creator.active,
                Creator.archived_at.is_(None),
            )
            .order_by(PlatformAccount.id)
            .limit(128)
        )
        if after is not None:
            q = q.where(PlatformAccount.id > after)
        rows = (await db.execute(q)).all()
        if not rows:
            break
        accounts = {}
        memory: dict[UUID, dict[str, Any]] = {}
        for aid, name, platform, revision, raw_cursor in rows:
            cursor: MonitorCursor | None = raw_cursor
            saved = prior.get(WATCH + str(aid))
            data = dict(saved.data) if saved and saved.data.get("revision") == revision else {}
            if cursor and cursor.cursor_data.get("revision") != revision:
                cursor = None
            since = stamp(data.get("since")) or now
            memory[aid] = {"revision": revision, "since": since.isoformat(), **data}
            accounts[aid] = Watch(aid, _label(name, aid), platform, revision, cursor, since)
        if collector.data.get("automatic") is True:
            result.extend(await _recordings(db, accounts, memory, now))
        all_watches.extend(accounts.values())
        for aid, data in memory.items():
            key = WATCH + str(aid)
            saved = prior.pop(key, None)
            if not saved:
                db.add(NoticeObservation(key=key, data=data, observed_at=now))
            elif saved.data != data:
                saved.data = data
                saved.observed_at = now
        after = rows[-1][0]
        if len(rows) < 128:
            break
    for removed in prior.values():
        await db.delete(removed)
    handoff = await db.get(NoticeObservation, HANDOFF)
    active_handoff = handoff if handoff and handoff.data.get("phase") != "resolved" else None
    alerts = monitor_signals(
        all_watches, credentials, active_handoff.data if active_handoff else {}, now
    )
    if active_handoff and not any(s.key == VERIFY for s in alerts):
        # 保留已处理的来源时间，防止 Collector 重试迟到的交接消息。
        active_handoff.data = {"opened": active_handoff.data["opened"], "phase": "resolved"}
        active_handoff.observed_at = now
    return result + alerts
