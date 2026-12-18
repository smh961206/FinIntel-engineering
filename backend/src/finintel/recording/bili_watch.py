"""只读等待指定下一场关场，随后一次性核验媒体和断流证据。"""

import argparse
import asyncio
from uuid import UUID

from sqlalchemy import select, text

from finintel.app_runtime import RuntimeContext
from finintel.collection.bili_next import NextBili
from finintel.config.models import Role
from finintel.db.models import LiveSession, PlatformAccount, RecordingRun
from finintel.db.session import Database
from finintel.recording.archive_check import audit


async def state(database: Database, plan: NextBili) -> str:
    async with database.session_factory.begin() as db:
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        prior = await db.get(LiveSession, plan.after)
        if not prior:
            raise ValueError("缺少上场")
        account = await db.get(PlatformAccount, prior.account_id)
        live = await db.get(LiveSession, plan.scope)
        if not live:
            if not account or not await plan.eligible(db, account):
                raise ValueError("预留失效或已错过该场")
            return "WAITING"
        if (live.account_id, live.room_id, live.creator_id) != (
            prior.account_id,
            prior.room_id,
            prior.creator_id,
        ) or live.detected_at <= prior.detected_at:
            raise ValueError("会话不匹配")
        if live.state == "CLOSED":
            return "CLOSED"
        if live.state == "INTERRUPTED":
            raise ValueError("监听中断")
        run = await db.scalar(
            select(RecordingRun.state)
            .where(RecordingRun.session_id == plan.scope)
            .order_by(RecordingRun.run_no.desc())
            .limit(1)
        )
        return f"{live.state}/{run or 'PENDING'}"


async def watch(plan: NextBili) -> int:
    runtime = await RuntimeContext.build(Role.API)
    try:
        previous = ""
        while True:
            current = await state(runtime.database, plan)
            if current != previous:
                print(current, flush=True)
                previous = current
            if current == "CLOSED":
                return await audit(
                    runtime.database,
                    runtime.settings.deployment.media_dir,
                    plan.scope,
                    require_disconnect=True,
                )
            await asyncio.sleep(30)
    finally:
        await runtime.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("after", type=UUID)
    parser.add_argument("scope", type=UUID)
    parser.add_argument("revision", type=int)
    args = parser.parse_args()
    try:
        raise SystemExit(asyncio.run(watch(NextBili(args.after, args.scope, args.revision))))
    except Exception as exc:
        print("单场验收未通过", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
