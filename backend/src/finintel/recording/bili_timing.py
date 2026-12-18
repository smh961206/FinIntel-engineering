"""只读采样本场下播确认窗口。与封存核验分开，未采全时不判通过。"""

import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select, text

from finintel.app_runtime import RuntimeContext
from finintel.collection.bili_next import NextBili
from finintel.config.models import Role
from finintel.db.models import LiveSession, MonitorCursor
from finintel.recording.bili_watch import state


@dataclass
class Window:
    start: datetime | None = None
    last: datetime | None = None
    samples: int = 0

    def sample(self, since: datetime, checked: datetime) -> None:
        if self.start != since:
            self.start, self.last, self.samples = since, None, 0
        if checked == self.last:
            return
        if self.last is None and checked != since:
            return
        if checked < since or (
            self.last and not timedelta(0) < checked - self.last <= timedelta(seconds=75)
        ):
            raise ValueError("观测间隔异常")
        self.last = checked
        self.samples += 1

    def seconds(self, ended: datetime) -> float | None:
        if (
            not self.start
            or not self.last
            or not timedelta(0) < ended - self.last <= timedelta(seconds=75)
        ):
            return None
        elapsed = (ended - self.start).total_seconds()
        if elapsed < 120:
            raise ValueError("下播确认不足 120 秒")
        return elapsed


async def measure(plan: NextBili) -> int:
    runtime = await RuntimeContext.build(Role.API)
    try:
        db = runtime.database
        window = Window()
        previous = ""
        while True:
            status = await state(db, plan)
            if status != previous:
                print(status, flush=True)
                previous = status
            if status == "CLOSED" or status.startswith("SUSPECT_END/"):
                async with db.session_factory.begin() as tx:
                    await tx.execute(
                        text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                    )
                    live = await tx.get(LiveSession, plan.scope)
                    if not live or (live.state == "CLOSED" and live.platform_state != "OFFLINE"):
                        raise ValueError("未正常下播")
                    if live.platform_state != "OFFLINE":
                        window = Window()
                    elif live.state == "CLOSED":
                        if not live.ended_at:
                            raise ValueError("缺少关场时间")
                        elapsed = window.seconds(live.ended_at)
                        if elapsed is None:
                            print("关场前连续观测证据不足")
                            return 3
                        print("下播确认秒数", elapsed, "关场前采样数", window.samples)
                        return 0
                    elif live.state == "SUSPECT_END":
                        cursor = (
                            await tx.scalars(
                                select(MonitorCursor).where(
                                    MonitorCursor.account_id == live.account_id,
                                    MonitorCursor.kind == "live",
                                )
                            )
                        ).one()
                        data = cursor.cursor_data
                        if (
                            cursor.state == "OFFLINE"
                            and data.get("session_id") == str(plan.scope)
                            and data.get("revision") == plan.revision
                            and cursor.last_success_at
                            and isinstance(data.get("offline_since"), str)
                        ):
                            window.sample(
                                datetime.fromisoformat(str(data["offline_since"])),
                                cursor.last_success_at,
                            )
                        else:
                            window = Window()
            else:
                window = Window()
            await asyncio.sleep(30 if status == "WAITING" else 10)
    finally:
        await runtime.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("after", type=UUID)
    parser.add_argument("scope", type=UUID)
    parser.add_argument("revision", type=int)
    args = parser.parse_args()
    try:
        raise SystemExit(asyncio.run(measure(NextBili(args.after, args.scope, args.revision))))
    except Exception as exc:
        print("计时核验未通过", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
