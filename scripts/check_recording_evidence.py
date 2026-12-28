"""在本机 API 容器只读核对指定时刻起首个可见自然场次。常规模式不读媒体。"""

import argparse
import asyncio
import json
import logging
from collections import Counter
from datetime import datetime
from itertools import pairwise
from typing import Any

from finintel.app_runtime import _database
from finintel.collection.poll_history import LivePollEntry
from finintel.config.models import Role
from finintel.db.models import AuditLog, LiveSession, PlatformAccount, RecordingRun
from finintel.db.pagination import page_snapshot
from finintel.db.session import Database
from finintel.history import visible
from finintel.live_read import detail_query
from finintel.recording.quality import run_trace, summarize
from finintel.recording.reclaim_status import cleanup_blocks
from sqlalchemy import select, text


async def evidence(database: Database, since: datetime) -> dict[str, Any]:
    if since.tzinfo is None:
        raise ValueError("时间须含时区")
    async with database.session() as db:
        await page_snapshot(db)
        await db.execute(text("SET LOCAL statement_timeout = '3s'"))
        synthetic = (
            select(RecordingRun.id)
            .where(
                RecordingRun.session_id == LiveSession.id,
                RecordingRun.process_info["synthetic"].astext == "true",
            )
            .exists()
        )
        row = (
            await db.execute(
                select(LiveSession, PlatformAccount.platform)
                .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
                .where(
                    LiveSession.detected_at >= since,
                    visible("live", LiveSession.id),
                    ~synthetic,
                    PlatformAccount.platform.in_(("douyin", "bilibili")),
                )
                .order_by(LiveSession.detected_at, LiveSession.id)
                .limit(1)
            )
        ).one_or_none()
        if not row:
            return {"样本": None}
        live, platform = row
        polls = (
            await db.scalars(
                select(AuditLog)
                .where(
                    AuditLog.operation == "live.poll_observed",
                    AuditLog.actor == "collector",
                    AuditLog.object_id == live.id,
                    AuditLog.changes["account"].astext == str(live.account_id),
                )
                .order_by(AuditLog.created_at, AuditLog.id)
                .limit(10001)
            )
        ).all()
        if len(polls) > 10000:
            raise ValueError("逐次记录超出单次核对上限")
        items = [
            LivePollEntry.model_validate(
                {**p.changes, "id": p.id, "checked_at": p.created_at}
            )
            for p in polls
        ]
        delays = [
            int((b.checked_at - a.next_at).total_seconds() * 1000)
            for a, b in pairwise(items)
            if a.next_at
        ]
        detail = (await db.execute(detail_query(live.id))).mappings().one()
        runs = detail.get("quality_runs") or []
        quality = summarize(live.detected_at, runs, detail.get("quality_gaps") or [])
        return {
            "平台": platform,
            "发现": live.detected_at,
            "状态": live.state,
            "结束": live.ended_at,
            "轮询次数": len(items),
            "结果计数": dict(Counter(p.status for p in items)),
            "首轮": [items[0].checked_at, items[0].status] if items else None,
            "末轮": [items[-1].checked_at, items[-1].status] if items else None,
            "缺耗时记录": sum(p.duration_ms is None for p in items),
            "下一轮完成相对计划最大差值毫秒": max(delays, default=None),
            "录制质量": quality.model_dump(mode="json") if quality else None,
            "录制运行": [
                t.model_dump(mode="json") for r in runs if (t := run_trace(r))
            ],
            "已知登记保护": cleanup_blocks(detail, None, runs),
        }


async def main() -> None:
    from finintel.config.loader import load_effective_settings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", type=datetime.fromisoformat, required=True)
    args = parser.parse_args()
    database = _database(load_effective_settings(role=Role.API))
    try:
        print(
            json.dumps(
                await evidence(database, args.since), ensure_ascii=False, default=str
            )
        )
    finally:
        await database.dispose()


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(main())
    except Exception as exc:  # noqa: BLE001  仅输出错误类型，避免连接信息外泄
        print("只读核对失败", type(exc).__name__)
        raise SystemExit(1) from None
