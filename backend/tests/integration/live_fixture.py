"""合成直播样本，无平台凭证或网络访问。"""

import os
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from finintel.ai.deepseek_pricing import ChatTokenTariff
from finintel.ai.prompts import PromptVersionService
from finintel.ai.service_policy import POLICY_KEY, PolicyVersion, ServicePolicy
from finintel.db.models import Content, Creator, LiveSession, PlatformAccount, Setting
from finintel.db.session import Database


def idle_archive_dsn() -> str:
    """默认套件及直播恢复用同一临时容器的空库，独立归档专项已有专用库。"""
    dsn = os.environ["M004_APP_ASYNC_DSN"]
    port = os.environ.get("PGPORT", "")
    if (
        not port.isdecimal()
        or not 1024 <= int(port) <= 65535
        or int(port) == 5432
        or dsn != f"postgresql+psycopg://finintel_app@127.0.0.1:{port}/finintel"
    ):
        raise ValueError("归档回归要求本机临时 PG 端口及应用连接")
    if os.environ.get("M004_ARCHIVE_IDLE") != "1":
        return dsn
    return dsn.removesuffix("finintel") + "m004_archive_idle"


def chat_tariff() -> ChatTokenTariff:
    """同库的文字处理适配器必须共享完整价目；分类用量仍由替身响应提供。"""
    price = {
        "cache_hit_input_per_million": "1",
        "cache_miss_input_per_million": "2",
        "output_per_million": "8",
    }
    return ChatTokenTariff.model_validate(
        {
            "effective_from": "2025-01-01T00:00:00Z",
            "peak_windows": [{"start": "09:00", "end": "12:00"}],
            "peak": price,
            "off_peak": price,
        }
    )


async def create_live(database: Database) -> tuple[UUID, UUID, UUID]:
    creator, content, account, session = (uuid4() for _ in range(4))
    now = datetime.now(UTC)
    async with database.session() as db, db.begin():
        db.add(Creator(id=creator, name="离线测试"))
        await db.flush()
        db.add(
            PlatformAccount(
                id=account,
                creator_id=creator,
                platform="bilibili",
                external_uid=str(creator.int),
                live_enabled=True,
                room_id="123",
                room_binding_state="VERIFIED",
            )
        )
        db.add(Content(id=content, creator_id=creator, kind="live", title="合成流", state="active"))
        await db.flush()
        db.add(
            LiveSession(
                id=session,
                content_id=content,
                creator_id=creator,
                account_id=account,
                room_id="123",
                platform_state="LIVE",
                state="ACTIVE",
                detected_at=now,
                clock_origin_at=now,
            )
        )
    return creator, content, session


def synthetic(
    seconds: int, *, timeout: int = 20, frequency: int = 440, loud: bool = False
) -> bytes:
    return subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=160x90:rate=5:duration={seconds}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={frequency}:sample_rate=16000:duration={seconds}"
            + (",volume=3" if loud else ""),
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-sc_threshold",
            "0",
            "-g",
            "10",
            "-bf",
            "0",
            "-c:a",
            "aac",
            "-f",
            "mpegts",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
        timeout=timeout,
    ).stdout


async def seed_system_budget(database: Database) -> None:
    async with database.session_factory.begin() as db:
        published = PolicyVersion(
            revision=1,
            published_at=datetime.now(UTC),
            policy=ServicePolicy.model_validate({"daily_limit": "5", "monthly_limit": "20"}),
        )
        if not await db.scalar(select(Setting).where(Setting.key == POLICY_KEY)):
            db.add(Setting(key=POLICY_KEY, value=published.model_dump(mode="json")))


@asynccontextmanager
async def temporary_summary_route(
    database: Database, revision: int, route: dict[str, Any]
) -> AsyncIterator[None]:
    """临时库已有系统预算时只覆盖 PT-010 路由。提交后子进程也能读取该版本。"""
    query = select(Setting).where(Setting.key == POLICY_KEY).with_for_update()
    async with database.session_factory.begin() as db:
        row = await db.scalar(query)
        previous = row.value if row is not None else None
        policy = (previous or {}).get("policy", {})
        value = {
            "revision": revision,
            "published_at": datetime.now(UTC).isoformat(),
            "policy": {**policy, "routes": {**policy.get("routes", {}), "PT-010": route}},
        }
        if row is None:
            db.add(Setting(key=POLICY_KEY, value=value))
        else:
            row.value = value
    try:
        yield
    finally:
        async with database.session_factory.begin() as db:
            row = await db.scalar(query)
            assert row is not None
            if previous is None:
                await db.delete(row)
            else:
                row.value = previous


@asynccontextmanager
async def temporary_summary_prompt(prompts: PromptVersionService, body: str) -> AsyncIterator[None]:
    """旧协议测试结束后还原原模板，下一场不沿用这个兼容样本。"""
    current = (await prompts.published_snapshot("PT-010")).task
    draft = await prompts.save_draft(
        code="PT-010",
        body=body,
        variables=current.variables,
        output_schema=current.output_schema,
        change_reason="旧协议兼容性回归",
    )
    await prompts.publish(draft.id)
    try:
        yield
    finally:
        await prompts.rollback(
            code="PT-010", target_revision=current.revision, reason="恢复临时库原总结模板"
        )
