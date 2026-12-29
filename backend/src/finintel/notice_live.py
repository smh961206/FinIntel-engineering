"""直播巡检只读业务事实。跨轮等待由独立观察行保存，不修改监控游标和录制。"""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.live_poll import probe_started_after
from finintel.collection.monitor_limits import cooldown_until
from finintel.db.models import (
    Creator,
    LiveSession,
    MonitorCursor,
    NoticeObservation,
    Notification,
    PlatformAccount,
    PlatformCredential,
    RecordingLease,
    RecordingRun,
)
from finintel.live_read import _input_stalled
from finintel.notices import Signal

FRESH = timedelta(seconds=75)
MISSING = timedelta(seconds=60)
STALL_CONFIRMATION = timedelta(seconds=30)
PLATFORMS = {"douyin": "抖音", "bilibili": "B 站"}
COLLECTOR = "live:collector"
COLLECTOR_WAIT = "live:collector:expected"
COLLECTOR_GRACE = timedelta(seconds=90)
HANDOFF = "live:handoff"
WATCH = "live:account:"
VERIFY = "auth:douyin:verify"


@dataclass
class LiveAssessment:
    """本轮可证明的解除原因和缺少证据的范围。"""

    resolutions: dict[str, str] = field(default_factory=dict)
    unverified_prefixes: tuple[str, ...] = ()

    def exit_recording(self, session: str, detail: str) -> None:
        for suffix in ("STALLED", "MISSING", "LEASE"):
            self.resolutions[f"recording:{session}:RECORDING_{suffix}"] = detail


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
    verified: bool = False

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


def handoff_evidence(
    data: dict[str, Any],
    state: str | None,
    checked: datetime | None,
    now: datetime,
    *,
    monitored: bool,
) -> dict[str, Any]:
    """交接过程中明确失效后，记住首次重新核验成功的时间，后续例行复核不移动此边界。"""
    if state in {"EXPIRED", "UNREADABLE", "REVOKED"} or (state is None and monitored):
        blocked = checked or stamp(data.get("invalid_at")) or now
        return {**data, "invalid_at": blocked.isoformat(), "valid_after": None}
    invalid = stamp(data.get("invalid_at"))
    if (
        invalid
        and state == "VALID"
        and checked
        and checked > invalid
        and not data.get("valid_after")
    ):
        return {**data, "valid_after": checked.isoformat()}
    return data


def invalid_auth(
    platform: str,
    state: str | None,
    checked: datetime | None,
    count: int,
    handoff: dict[str, Any],
) -> Signal | None:
    opened = handoff.get("opened") if platform == "douyin" else None
    if (
        state not in {"EXPIRED", "UNREADABLE", "REVOKED"}
        and not (state is None and count)
        and not (opened and handoff.get("invalid_at") and not handoff.get("valid_after"))
    ):
        return None
    # 仍是同一次交接。更新原通知，禁止把更明确的失效证据作为已恢复而关闭。
    return Signal(
        key=VERIFY if opened else f"auth:{platform}:invalid",
        reason="AUTH_INVALID",
        severity="critical",
        title=f"{PLATFORMS[platform]}授权不可用",
        body=f"请检查平台授权，已启用监控的账号共 {count} 个。",
        target="auth",
        platform=platform,
        evidence=(f"{opened}:" if opened else "") + f"{state}:{checked}:{count}",
    )


async def inspect_handoff(
    db: AsyncSession, data: dict[str, Any], now: datetime
) -> tuple[dict[str, Any], Signal | None]:
    """交接即时发布和采集器未登记时，只读已有授权状态，不凭此确认房间恢复。"""
    credential = (
        await db.execute(
            select(PlatformCredential.state, PlatformCredential.checked_at).where(
                PlatformCredential.platform == "douyin", PlatformCredential.revoked_at.is_(None)
            )
        )
    ).first()
    state, checked = credential if credential else (None, None)
    scope = data["scope"]
    updated = handoff_evidence(data, state, checked, now, monitored=bool(scope))
    return updated, invalid_auth("douyin", state, checked, len(scope), updated)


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
    invalid = invalid_auth(platform, state, checked, len(accounts), handoff)
    if invalid:
        return invalid
    if platform == "douyin":
        opened = stamp(handoff.get("opened"))
        if opened is not None:
            phase = handoff["phase"]
            recovered = stamp(handoff.get("valid_after"))
            cutoff = max(opened, recovered) if recovered else opened
            # 成功领取和验证层消失都不能代替成功身份复核或下一次有效观测。
            waiting = [
                w
                for w in accounts
                if [str(w.account), w.revision] in handoff["scope"]
                and not (w.fresh(now) and w.cursor and probe_started_after(w.cursor, cutoff))
            ]
            verified = state == "VALID" and checked is not None and checked > opened
            if not handoff["identity"] and state == "VALID" and not waiting:
                verified = True
            if now >= opened + FRESH and phase in {"pending", "claimed"}:
                phase = "incomplete"
            if phase in {"pending", "claimed"} or not verified or waiting or blocked:
                event = handoff["event"]
                if recovered:
                    phase = "checking"
                    event = f"recheck:{recovered.isoformat()}"
                return verification(phase, opened, event, len(blocked))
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
            w for w in accounts if w.cursor and (until := cooldown_until(w.cursor)) and until > now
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


def _reset_recording(memory: dict[str, Any]) -> None:
    for key in ("session", "missing_since", "reported", "stalled_since", "stall_pending"):
        memory.pop(key, None)


def _received_after(run: RecordingRun, cutoff: datetime | None, now: datetime) -> bool:
    """只信本次运行时间范围内的收件，同一时刻或乱序到达的旧首包不能解除停滞。"""
    return any(
        received is not None
        and run.started_at <= received <= now
        and (not run.ended_at or received <= run.ended_at)
        and (not cutoff or received > cutoff)
        for received in (
            stamp(run.process_info.get(k))
            for k in (
                "input_first_media_at",
                "input_last_media_at",
                "stream_first_media_after_reconnect_at",
            )
        )
    )


def _closing_recording(info: dict[str, Any]) -> bool:
    return info.get("stop_reason") in {"OFFLINE", "STREAM_ENDED"} or info.get(
        "stop_error_stage"
    ) in {"FINALIZE", "PUBLISH"}


def recording_signals(
    w: Watch,
    live: LiveSession,
    run: RecordingRun | None,
    lease: RecordingLease | None,
    stalled: bool,
    memory: dict[str, Any],
    now: datetime,
    *,
    assessment: LiveAssessment | None = None,
) -> list[Signal]:
    """停滞属于同一场中断，租约属于当前运行，二者不能互相代替。"""
    result = []
    evidence = assessment or LiveAssessment()
    session = str(live.id)

    def alert(reason: str, title: str, body: str, source: str) -> Signal:
        return Signal(
            key=f"recording:{session}:{reason}",
            reason=reason,
            severity="critical",
            title=f"{w.name} · {title}",
            body=body,
            target="live",
            object_id=live.id,
            platform=w.platform,
            evidence=source,
            continuous=reason == "RECORDING_STALLED",
        )

    if memory.get("session") != session or memory.get("revision", w.revision) != w.revision:
        if old := memory.get("session"):
            evidence.exit_recording(old, "直播场次或监控绑定已变更，原范围结束。")
        _reset_recording(memory)
    memory.update(session=session, revision=w.revision)
    memory.setdefault("stalled_since", None)
    info = run.process_info if run else {}
    manual = info.get("manual_stop") or info.get("stop_reason") == "MANUAL"
    if live.ended_at or live.state in {"CLOSED", "INTERRUPTED"} or manual:
        evidence.exit_recording(
            session, "已手动停止本场录制。" if manual else "直播已结束或退出监控。"
        )
        _reset_recording(memory)
        return []
    active = live.state == "ACTIVE"
    ongoing = bool(run and not run.ended_at and run.state not in {"STOPPING", "FINALIZING"})
    lease_lost = False
    if active and run and ongoing:
        lease_lost = not (
            lease
            and lease.account_id == w.account
            and lease.session_id == live.id
            and lease.owner_id == str(run.id)
            and lease.fence == run.fence
            and lease.expires_at > now
        )
        if lease_lost:
            result.append(
                alert(
                    "RECORDING_LEASE",
                    "录制租约失效",
                    "当前录制没有匹配的有效租约，请查看录制诊断。",
                    str(run.id),
                )
            )
        if stalled and not stamp(memory.get("stalled_since")):
            # SQL _input_stalled 已验证时间及运行。持久化起点，不以新运行的编号重复计次。
            since = stamp(info.get("media_stall_at")) or now
            memory["stalled_since"] = since.isoformat()
            # 下播时最后一次 LIVE 可能来自停滞之前。既有告警沿用原解除条件。
            memory["stall_pending"] = True

    interrupted = stamp(memory.get("stalled_since"))
    if interrupted:
        if (
            not run
            or stalled
            or lease_lost
            or (run.session_id and run.session_id != live.id)
            or not _received_after(run, interrupted, now)
        ):
            if memory.get("stall_pending"):
                cursor = w.cursor
                same = w.info.get("session_id") == session and (
                    not live.external_session_key
                    or w.info.get("provider_room_id") == live.external_session_key
                )
                fresh = same and w.fresh(now)
                if (
                    live.state in {"SUSPECT_END", "FINALIZING"}
                    or live.platform_state == "OFFLINE"
                    or (fresh and cursor and cursor.state == "OFFLINE")
                ):
                    return result
                # 有开始时刻时必须是停滞后发起的探测。旧游标仅有完成时间。
                confirmed_live = (
                    fresh
                    and cursor
                    and cursor.state == "LIVE"
                    and live.platform_state == "LIVE"
                    and (
                        probe_started_after(cursor, interrupted)
                        or (
                            "probe_started_at" not in w.info
                            and cursor.last_success_at == interrupted
                        )
                    )
                )
                # 收尾期间旧 LIVE、迟到的探测或跨房间结果不能变成停滞告警。
                # 确认同场重新开播须以停录后发起的探测为准。失租单独告警。
                closing = bool(
                    run and (run.state in {"STOPPING", "FINALIZING"} or _closing_recording(info))
                )
                if closing:
                    if not (
                        confirmed_live
                        and cursor
                        and run
                        and run.ended_at
                        and probe_started_after(cursor, run.ended_at)
                    ):
                        return result
                elif not confirmed_live and (
                    now - interrupted < STALL_CONFIRMATION
                    or (
                        cursor
                        and cursor.state == "LIVE"
                        and (not same or not probe_started_after(cursor, interrupted))
                    )
                ):
                    return result
                memory.pop("stall_pending", None)
            result.append(
                alert(
                    "RECORDING_STALLED",
                    "媒体输入停滞",
                    "录制器未收到新媒体，请查看接收进度。",
                    interrupted.isoformat(),
                )
            )
            return result
        evidence.resolutions[f"recording:{session}:RECORDING_STALLED"] = "同场已收到新的媒体。"
        _reset_recording(memory)
        memory.update(session=session, stalled_since=None)
    previous = stamp(memory.pop("missing_since", None))
    reported = memory.pop("reported", False)
    if not active or (run and not run.ended_at and not ongoing):
        return result
    if run and ongoing and _received_after(run, None, now):
        evidence.resolutions[f"recording:{session}:RECORDING_MISSING"] = "同场已收到新的媒体。"
        return result
    cursor = w.cursor
    confirmed = bool(
        live.platform_state == "LIVE"
        and cursor
        and w.fresh(now)
        and cursor.state == "LIVE"
        and w.info.get("session_id") == session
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
        and _closing_recording(info)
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


def missing_session(
    w: Watch, memory: dict[str, Any], now: datetime, assessment: LiveAssessment
) -> Signal | None:
    """监控已有持续开播证据，但当前绑定还没有对应场次。不能凭一次 LIVE 判漏录。"""
    key = f"monitor:{w.account}:{w.revision}:session"
    prior = memory.pop("unmatched_live", {})
    cursor = w.cursor
    if not w.verified or not cursor or not w.fresh(now):
        if prior.get("reported"):
            memory["unmatched_live"] = prior
            assessment.unverified_prefixes += (key,)
        return None
    if cursor.state != "LIVE" or w.info.get("session_id"):
        return None
    checked = cursor.last_success_at
    assert checked is not None
    room = w.info.get("provider_room_id")
    first = stamp(prior.get("first"))
    last = stamp(prior.get("last"))
    if (
        not first
        or not last
        or not first <= last <= checked <= last + FRESH
        or prior.get("room") != room
    ):
        first = checked
    reported = checked - first >= MISSING
    memory["unmatched_live"] = {
        "first": first.isoformat(),
        "last": checked.isoformat(),
        "room": room,
        "reported": reported,
    }
    if not reported:
        return None
    return Signal(
        key=key,
        reason="MONITOR_SESSION_MISSING",
        severity="critical",
        title=f"{PLATFORMS[w.platform]} · {w.name}的开播未关联场次",
        body="已持续观测到至少 60 秒开播信号，未找到对应场次。请检查房间绑定和直播监控。",
        target="monitors",
        platform=w.platform,
        object_id=w.account,
        evidence=first.isoformat(),
    )


async def _recordings(
    db: AsyncSession,
    accounts: dict[UUID, Watch],
    memory: dict[UUID, dict[str, Any]],
    now: datetime,
    assessment: LiveAssessment,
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
            LiveSession.state.in_(("ACTIVE", "SUSPECT_END", "FINALIZING")),
        )
    )
    result = []
    active = set()
    for live, run, lease, stalled in rows:
        active.add(live.account_id)
        memory[live.account_id].pop("unmatched_live", None)
        result.extend(
            recording_signals(
                accounts[live.account_id],
                live,
                run,
                lease,
                bool(stalled),
                memory[live.account_id],
                now,
                assessment=assessment,
            )
        )
    for key in accounts.keys() - active:
        if session := memory[key].get("session"):
            assessment.exit_recording(session, "直播已结束或原房间不再监控。")
        _reset_recording(memory[key])
        if signal := missing_session(accounts[key], memory[key], now, assessment):
            result.append(signal)
    return result


def _enabled_accounts() -> tuple[ColumnElement[bool], ...]:
    return (
        PlatformAccount.live_enabled.is_(True),
        PlatformAccount.archived_at.is_(None),
        Creator.active.is_(True),
        Creator.archived_at.is_(None),
    )


async def _collector_wait(
    db: AsyncSession, now: datetime, expected: bool, assessment: LiveAssessment
) -> list[Signal]:
    """保留第一次应登记的时间。Scheduler 换代不能无限重置启动宽限。"""
    waiting = await db.get(NoticeObservation, COLLECTOR_WAIT)
    if not expected:
        if waiting:
            await db.delete(waiting)
        return []
    assessment.unverified_prefixes = ("recording:", "monitor:", "auth:")
    if not waiting:
        db.add(NoticeObservation(key=COLLECTOR_WAIT, data={}, observed_at=now))
        return []
    if now - waiting.observed_at <= COLLECTOR_GRACE:
        return []
    return [
        Signal(
            key="monitor:collector",
            reason="MONITOR_STALE",
            severity="critical",
            title="采集器尚未登记",
            body="直播监控已启用，超过 90 秒仍未收到采集器的运行状态，请检查采集服务。",
            target="monitors",
            evidence=waiting.observed_at.isoformat(),
        )
    ]


async def live_signals(
    db: AsyncSession, now: datetime, *, assessment: LiveAssessment | None = None
) -> list[Signal]:
    """只消费采集器登记的能力；Scheduler 自己的运行模式不代表是否要开录。"""
    evidence = assessment or LiveAssessment()
    collector = await db.get(NoticeObservation, COLLECTOR)
    if collector and not isinstance(collector.data.get("automatic"), bool):
        # 仅显式 False 表示只监控，缺失能力字段不能作为关闭录制提醒的依据。
        collector = None
    handoff = await db.get(NoticeObservation, HANDOFF)
    active_handoff = handoff if handoff and handoff.data.get("phase") != "resolved" else None
    if not collector:
        enabled = await db.scalar(
            select(PlatformAccount.id)
            .join(Creator, Creator.id == PlatformAccount.creator_id)
            .where(*_enabled_accounts())
            .limit(1)
        )
        if enabled or active_handoff:
            incomplete = await _collector_wait(db, now, True, evidence)
            # 即使采集器还没登记，也能从启用账号和平台授权独立证明当前失效。
            # 采集恢复前不据此解除旧告警，抖音本人验证由下方交接证据单独处理。
            if enabled:
                auth_rows = (
                    await db.execute(
                        select(
                            PlatformAccount.platform,
                            func.count(),
                            PlatformCredential.state,
                            PlatformCredential.checked_at,
                        )
                        .select_from(PlatformAccount)
                        .join(Creator, Creator.id == PlatformAccount.creator_id)
                        .outerjoin(
                            PlatformCredential,
                            and_(
                                PlatformCredential.platform == PlatformAccount.platform,
                                PlatformCredential.revoked_at.is_(None),
                            ),
                        )
                        .where(*_enabled_accounts(), PlatformAccount.platform.in_(tuple(PLATFORMS)))
                        .group_by(
                            PlatformAccount.platform,
                            PlatformCredential.state,
                            PlatformCredential.checked_at,
                        )
                    )
                ).all()
                for source, count, credential, stamp_at in auth_rows:
                    if active_handoff and source == "douyin":
                        continue
                    if alert := invalid_auth(source, credential, stamp_at, count, {}):
                        incomplete.append(alert)
            if active_handoff:
                active_handoff.data, invalid = await inspect_handoff(db, active_handoff.data, now)
                if invalid:
                    incomplete.append(invalid)
            return incomplete
    result = await _collector_wait(db, now, False, evidence)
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
                PlatformAccount.room_binding_state,
                MonitorCursor,
            )
            .join(Creator, Creator.id == PlatformAccount.creator_id)
            .outerjoin(
                MonitorCursor,
                and_(MonitorCursor.account_id == PlatformAccount.id, MonitorCursor.kind == "live"),
            )
            .where(*_enabled_accounts())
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
        for aid, name, platform, revision, binding, raw_cursor in rows:
            cursor: MonitorCursor | None = raw_cursor
            saved = prior.get(WATCH + str(aid))
            data = dict(saved.data) if saved and saved.data.get("revision") == revision else {}
            if saved and not data and saved.data.get("session"):
                evidence.exit_recording(saved.data["session"], "监控绑定已变更，原范围结束。")
            if cursor and cursor.cursor_data.get("revision") != revision:
                cursor = None
            since = stamp(data.get("since")) or now
            memory[aid] = {"revision": revision, "since": since.isoformat(), **data}
            accounts[aid] = Watch(
                aid, _label(name, aid), platform, revision, cursor, since, binding == "VERIFIED"
            )
        if collector and collector.data.get("automatic") is True:
            # ADR-300 只保存 session。升级时接住正在提醒的停滞，避免换代丢掉故障起点。
            legacy = {
                data["session"]: data
                for data in memory.values()
                if data.get("session") and "stalled_since" not in data
            }
            if legacy:
                for sid, start in await db.execute(
                    select(Notification.object_id, Notification.created_at).where(
                        Notification.reason == "RECORDING_STALLED",
                        Notification.resolved_at.is_(None),
                        Notification.object_id.in_([UUID(key) for key in legacy]),
                    )
                ):
                    legacy[str(sid)]["stalled_since"] = start.isoformat()
            result.extend(await _recordings(db, accounts, memory, now, evidence))
        else:
            for data in memory.values():
                if old := data.get("session"):
                    evidence.exit_recording(old, "自动录制已关闭，原监控范围结束。")
                _reset_recording(data)
                data.pop("unmatched_live", None)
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
        if old := removed.data.get("session"):
            evidence.exit_recording(old, "账号已停用或移出监控范围。")
        await db.delete(removed)
    if not collector:
        return []
    if (all_watches or active_handoff) and now - collector.observed_at > COLLECTOR_GRACE:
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
    if active_handoff:
        state, checked = credentials.get("douyin", (None, None))
        active_handoff.data = handoff_evidence(
            active_handoff.data,
            state,
            checked,
            now,
            monitored=any(w.platform == "douyin" for w in all_watches),
        )
    alerts = monitor_signals(
        all_watches, credentials, active_handoff.data if active_handoff else {}, now
    )
    if active_handoff and not any(s.key == VERIFY for s in alerts):
        # 保留已处理的来源时间，防止 Collector 重试迟到的交接消息。
        active_handoff.data = {"opened": active_handoff.data["opened"], "phase": "resolved"}
        active_handoff.observed_at = now
        evidence.resolutions[VERIFY] = "授权已复核，原绑定的监控已恢复或退出范围。"
    return result + alerts
