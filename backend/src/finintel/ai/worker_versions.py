"""只核对已开始接单的进程，不传递密钥、模型参数或任务内容。"""

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.service_runtime import SERVICE_KEYS, _set
from finintel.db.models import Setting

PREFIX = "external_services.worker."
SHARED = "credential"
PUBLISHED = {
    **{f"external_services.runtime.{name}.published": name for name in SERVICE_KEYS},
    "external_services.credentials.deepseek.published": SHARED,
}


async def published(db: AsyncSession) -> dict[str, int]:
    rows = await db.execute(
        select(Setting.key, Setting.value["revision"].astext).where(Setting.key.in_(PUBLISHED))
    )
    return {PUBLISHED[k]: int(v) for k, v in rows}


async def fleet(db: AsyncSession) -> dict[str, dict[str, object]]:
    rows = await db.execute(
        select(Setting.key, Setting.value).where(
            Setting.key.startswith(PREFIX, autoescape=True),
            Setting.updated_at >= func.clock_timestamp() - timedelta(seconds=45),
        )
    )
    return {k.removeprefix(PREFIX): v for k, v in rows}


def progress(
    workers: dict[str, dict[str, object]], name: str, target: int, loaded: int | None
) -> tuple[int | None, str]:
    main = [r for r in workers.values() if r.get("batch") is False]
    batch = [r for r in workers.values() if r.get("batch") is True]
    pro = name == "deepseek.pro"
    expected = 1 if pro else 3
    if len(main) != 1 or (not pro and len(batch) != 2):
        return None, "等待后台进程确认"
    rows = main if pro else main + batch
    ready = [r.get(name) for r in rows if r.get("phase") != "switching"]
    count = ready.count(target)
    detail = f"{count}/{expected} 台已加载 V{target}"
    if count < expected:
        if any(r.get("phase") == "failed" for r in rows):
            detail += "，加载失败，将重试"
        elif any(r.get("phase") == "busy" for r in rows):
            detail += "，等待在途任务完成"
        else:
            detail += "，正在核对"
    agreed = loaded if loaded and ready.count(loaded) == expected else None
    return agreed, detail


async def report(
    db: AsyncSession, instance: str, batch: bool, current: dict[str, int], phase: str
) -> None:
    await _set(db, PREFIX + instance, {**current, "batch": batch, "phase": phase})


async def claim_switch(
    db: AsyncSession, instance: str, batch: bool, current: dict[str, int], target: dict[str, int]
) -> bool:
    # 同一时刻只允许一个消费者进入交接。外部发布另由 WorkerControl 互斥。
    if not await db.scalar(select(func.pg_try_advisory_xact_lock(0x46494E, 0x434647))):
        return False
    if await published(db) != target:
        return False
    workers = await fleet(db)
    if any(r.get("phase") == "switching" for r in workers.values()):
        return False
    await report(db, instance, batch, current, "switching")
    return True
