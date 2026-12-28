"""仅在所有账号空闲时逐场核对可见历史的副本预览，不读媒体正文、不回收。"""

import asyncio
import json
import logging
from collections import Counter
from datetime import UTC, datetime

from fastapi import HTTPException
from finintel.app_runtime import _database
from finintel.config.loader import load_effective_settings
from finintel.config.models import Role
from finintel.db.models import LiveSession, PlatformAccount, RecordingRun
from finintel.db.pagination import page_snapshot
from finintel.history import visible
from finintel.recording.cleanup_preview import cleanup_preview
from finintel.recording.reclaim_status import recording_protected
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError


async def main() -> None:
    settings = load_effective_settings(role=Role.API)
    database = _database(settings)
    try:
        async with database.session() as db:
            await page_snapshot(db)
            await db.execute(text("SET LOCAL statement_timeout = '3s'"))
            if await recording_protected(db):
                raise RuntimeError("录制保护生效")
            synthetic = (
                select(RecordingRun.id)
                .where(
                    RecordingRun.session_id == LiveSession.id,
                    RecordingRun.process_info["synthetic"].astext == "true",
                )
                .exists()
            )
            rows = (
                await db.execute(
                    select(
                        LiveSession.id,
                        LiveSession.creator_id,
                        PlatformAccount.platform,
                        LiveSession.detected_at,
                    )
                    .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
                    .where(
                        visible("live", LiveSession.id),
                        ~synthetic,
                        PlatformAccount.platform.in_(("bilibili", "douyin")),
                        LiveSession.state == "CLOSED",
                    )
                    .order_by(LiveSession.detected_at.desc(), LiveSession.id)
                    .limit(101)
                )
            ).all()
        counts: Counter[str] = Counter()
        for sid, _, platform, detected in rows[:100]:
            async with database.session() as db:
                await page_snapshot(db)
                if await recording_protected(db):
                    raise RuntimeError("录制保护生效")
            result = await cleanup_preview(database, settings.deployment.media_dir, sid)
            counts[platform] += 1
            if result.candidate_bytes is not None:
                counts["已核实大小"] += 1
                counts["副本逻辑字节"] += result.candidate_bytes
            print(
                json.dumps(
                    [
                        platform,
                        detected.isoformat(),
                        result.candidate_bytes,
                        [(g.kind, g.count, g.size_bytes) for g in result.groups],
                        result.blocks,
                    ],
                    ensure_ascii=False,
                ),
                flush=True,
            )
            await asyncio.sleep(0.25)
        print(
            json.dumps(
                {
                    "完成时间": datetime.now(UTC).isoformat(),
                    "统计": counts,
                    "博主数": len({r.creator_id for r in rows[:100]}),
                    "有更多": len(rows) > 100,
                },
                ensure_ascii=False,
            )
        )
    finally:
        await database.dispose()


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(main())
    except (
        SQLAlchemyError,
        HTTPException,
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        TypeError,
    ) as exc:
        print("核对中止，不能视为完整结果", type(exc).__name__)
        raise SystemExit(1) from None
