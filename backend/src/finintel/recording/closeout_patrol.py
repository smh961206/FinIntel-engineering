"""Scheduler 单场轮查与按需复核共用入口。仅输出脱敏的本机诊断记录。"""

import argparse
import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import LiveSession, PlatformAccount, RecordingRun
from finintel.db.pagination import page_snapshot
from finintel.db.session import Database
from finintel.history import visible

from .closeout_audit import Report, inspect_session
from .reclaim_status import recording_protected
from .retirement import recording_files_retired

PREFIX = "下播验收 "
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Check:
    due: datetime
    digest: str


def choose(ids: Collection[UUID], checked: dict[UUID, Check], now: datetime) -> UUID | None:
    # 先轮到从未检查的场次，再选最早到期的。单场异常也要让出本轮。
    for sid in checked.keys() - set(ids):
        del checked[sid]
    return min(
        (sid for sid in ids if sid not in checked or checked[sid].due <= now),
        key=lambda sid: checked[sid].due if sid in checked else datetime.min.replace(tzinfo=UTC),
        default=None,
    )


async def candidates(db: AsyncSession, since: datetime, now: datetime) -> list[UUID]:
    excluded = (
        select(RecordingRun.id)
        .where(
            RecordingRun.session_id == LiveSession.id,
            or_(RecordingRun.process_info["synthetic"].astext == "true", recording_files_retired()),
        )
        .exists()
    )
    q = (
        select(LiveSession.id)
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .where(
            LiveSession.state.in_(("CLOSED", "INTERRUPTED")),
            LiveSession.ended_at.between(since, now),
            visible("live", LiveSession.id),
            PlatformAccount.platform.in_(("douyin", "bilibili")),
            ~excluded,
        )
        .order_by(LiveSession.ended_at.desc(), LiveSession.id)
    )
    return list(await db.scalars(q))


def session_filter(ids: list[UUID], identity: UUID | str) -> list[UUID]:
    prefix = str(identity).replace("-", "").lower()
    if not re.fullmatch("[a-f0-9]{8,32}", prefix):
        raise ValueError("场次标识格式无效")
    matches = [i for i in ids if i.hex.startswith(prefix)]
    if len(matches) > 1:
        raise ValueError("场次标识不唯一")
    return matches


async def check_once(
    database: Database,
    checked: dict[UUID, Check],
    *,
    since: datetime | None = None,
    session_id: UUID | str | None = None,
) -> Report | None:
    now = datetime.now(UTC)
    sid = None
    try:
        async with asyncio.timeout(12), database.session() as db:
            await page_snapshot(db)
            for setting in (
                "statement_timeout='3s'",
                "lock_timeout='250ms'",
                "max_parallel_workers_per_gather=0",
                "jit=off",
            ):
                await db.execute(text("SET LOCAL " + setting))
            if await recording_protected(db):
                return {"暂缓": "有受保护直播或录制"}
            ids = await candidates(db, since or now - timedelta(days=7), now)
            if session_id is not None:
                ids = session_filter(ids, session_id)
            sid = choose(ids, checked, now)
            if sid is None:
                return None
            live, platform = (
                await db.execute(
                    select(LiveSession, PlatformAccount.platform)
                    .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
                    .where(LiveSession.id == sid)
                )
            ).one()
            result = await inspect_session(db, live, platform)
    except Exception as exc:
        if sid is None:
            raise
        result = {"场次": sid.hex[:12], "核验失败": type(exc).__name__}
    # 不保留原文或模型输入。状态未变只更新下次检查时间。
    digest = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    previous = checked.get(sid)
    wait = any(result.get("待处理", {}).values()) or result.get("整场总结", {}).get("状态") in (
        "WAITING",
        "PROCESSING",
    )
    delay = 120 if wait or "核验失败" in result else 1800
    checked[sid] = Check(now + timedelta(seconds=delay), digest)
    if previous and previous.digest == digest:
        return None
    return {"核验时间": now.isoformat(), **result}


async def patrol(database: Database) -> None:
    checked: dict[UUID, Check] = {}
    while True:
        try:
            report = await check_once(database, checked)
            if report and "暂缓" not in report:
                print(
                    PREFIX + json.dumps(report, ensure_ascii=False, separators=(",", ":")),
                    flush=True,
                )
        except Exception as exc:
            logger.warning("下播核验未完成 error=%s", type(exc).__name__)
        await asyncio.sleep(30)


async def main() -> int:
    from finintel.app_runtime import _database
    from finintel.config.loader import load_effective_settings
    from finintel.config.models import Role

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", help="指定完整场次 UUID 或至少八位唯一前缀")
    parser.add_argument(
        "--since", type=datetime.fromisoformat, help="下播时间下限，含时区，默认近七天"
    )
    args = parser.parse_args()
    if args.since and args.since.tzinfo is None:
        parser.error("请提供含时区的时间")
    database = _database(load_effective_settings(role=Role.SCHEDULER))
    try:
        result = await check_once(database, {}, since=args.since, session_id=args.session)
        print(json.dumps(result or {"样本": None}, ensure_ascii=False, indent=2))
        return 0 if result and "核验失败" not in result and "暂缓" not in result else 2
    finally:
        await database.dispose()


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        raise SystemExit(asyncio.run(main()))
    except Exception as exc:
        print("下播核验未完成", type(exc).__name__)
        raise SystemExit(1) from None
