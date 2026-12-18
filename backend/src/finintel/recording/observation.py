"""72 小时只读采样。仅记录监控新鲜度、在录运行、租约及媒体盘余量，不代替并发压测。"""

import asyncio
import json
import shutil
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic

from sqlalchemy import and_, func, select, text
from sqlalchemy.exc import SQLAlchemyError

from finintel.db.models import MonitorCursor, PlatformAccount, RecordingLease, RecordingRun
from finintel.db.session import Database


async def sample(db: Database, root: Path) -> dict[str, int]:
    async with db.session_factory.begin() as tx:
        await tx.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        now = await tx.scalar(select(func.now()))
        assert now is not None
        account, cursor = PlatformAccount, MonitorCursor
        ages = list(
            await tx.scalars(
                select(cursor.last_success_at)
                .select_from(account)
                .outerjoin(cursor, and_(cursor.account_id == account.id, cursor.kind == "live"))
                .where(account.live_enabled, account.archived_at.is_(None))
            )
        )
        active = select(RecordingRun.session_id).where(RecordingRun.ended_at.is_(None))
        leases = select(RecordingLease.session_id).where(RecordingLease.expires_at > now)
        sessions = list(await tx.scalars(active))
        valid = set(await tx.scalars(leases))
    return {
        "enabled": len(ages),
        "stale": sum(
            t is None or not timedelta(0) <= now - t <= timedelta(seconds=75) for t in ages
        ),
        "runs": len(sessions),
        "leases": len(valid),
        "without_lease": sum(s not in valid for s in sessions),
        "duplicates": len(sessions) - len(set(sessions)),
        "free_mib": shutil.disk_usage(root).free // (1024**2),
    }


async def observe(db: Database, root: Path, *, seconds: int = 72 * 3600) -> int:
    start = monotonic()
    samples = errors = alerts = pauses = recovery = peak = 0
    last = time.time()
    previous = False
    while True:
        try:
            values = await sample(db, root)
        except (SQLAlchemyError, OSError):
            errors += 1
            values = {"sample_error": 1}
        now = time.time()
        if not 0 <= now - last <= 90:
            pauses += 1
        last = now
        samples += 1
        peak = max(peak, values.get("runs", 0))
        abnormal = any(
            values.get(k) for k in ("sample_error", "stale", "without_lease", "duplicates")
        )
        alerts += int(abnormal)
        recovery += int(previous and not abnormal and bool(values.get("enabled")))
        previous = abnormal
        elapsed = monotonic() - start
        print(
            json.dumps({"at": datetime.now(UTC).isoformat(), "elapsed_s": int(elapsed), **values}),
            flush=True,
        )
        if elapsed >= seconds:
            print(
                json.dumps(
                    {
                        "result": "OBSERVED",
                        "samples": samples,
                        "errors": errors,
                        "alerts": alerts,
                        "sampling_pauses": pauses,
                        "recoveries": recovery,
                        "peak_runs": peak,
                    }
                ),
                flush=True,
            )
            return 1 if errors or alerts or pauses else 0
        await asyncio.sleep(min(60, seconds - elapsed))
