"""主 Worker 的扫描证据。只传调度结论，不重读媒体或复制模型输入。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from finintel.db.models import LiveSession, NoticeObservation
from finintel.live_policy import STAGES, Stage, _eligible
from finintel.task_stages import task_stage

if TYPE_CHECKING:
    from finintel.db.session import Database
    from finintel.runtime.service import TaskDraft

logger = logging.getLogger(__name__)
REGISTRY = "pipeline.registry"
SCOPE = "pipeline.scope."


@dataclass
class ScanPage:
    stage: Stage
    session: UUID
    missing: dict[str, dict[str, str]] = field(default_factory=dict)

    @contextmanager
    def tracking(self) -> Iterator[None]:
        token = _current.set(self)
        try:
            yield
        finally:
            _current.reset(token)

    def missed(self, draft: TaskDraft) -> None:
        kind = task_stage(draft.kind, {"semantic_inputs": draft.semantic_inputs})
        if STAGES.get(kind) != self.stage:
            return
        # 业务幂等键包含冻结输入和配置版本。仅另存复核归属、产物需要的内部编号。
        spec = draft.semantic_inputs
        item = {"content": str(draft.content_id)}
        if draft.task_id:
            item["task"] = str(draft.task_id)
        if self.stage == "asr":
            audio = spec.get("audio")
            if isinstance(audio, dict) and audio.get("run_id"):
                item["run"] = str(audio["run_id"])
            if draft.hold_artifact_id:
                item["artifact"] = str(draft.hold_artifact_id)
        if self.stage == "correction":
            item["segment"] = str(spec["segment_id"])
            item["raw"] = str(spec["raw_version_id"])
        if self.stage == "reading":
            item["document"] = draft.scope_key
            item["digest"] = str(spec["digest"])
        if self.stage in ("timeline", "summary"):
            item["base"] = str(spec.get("base") or "")
            item["digest"] = str(spec["digest"])
        self.missing[draft.idempotency_key()] = item


_current: ContextVar[ScanPage | None] = ContextVar("pipeline_scan_page", default=None)


@contextmanager
def observe_submission(draft: TaskDraft) -> Iterator[None]:
    """只观察已完成业务准入的最终建单。成功或幂等命中都不是缺单。"""
    try:
        yield
    except Exception:
        page = _current.get()
        if page is not None:
            try:
                page.missed(draft)
            except Exception as exc:
                logger.warning("无法记录调度证据 error=%s", type(exc).__name__)
        raise


@dataclass
class _Round:
    missing: dict[str, dict[str, str]] = field(default_factory=dict)
    seen: set[str] = field(default_factory=set)
    retrying: set[str] = field(default_factory=set)


class PipelineObserver:
    """按单场完整翻页收束候选。数据库写入由独立协程合并，不占用调度事务。"""

    def __init__(self, stages: dict[Stage, int], now: datetime) -> None:
        self.started = now
        self.worker = str(uuid4())
        self.periods = stages
        self.scans: dict[Stage, str] = {}
        self.rounds: dict[str, _Round] = {}
        self.changes: dict[str, tuple[datetime, dict[str, Any]]] = {}
        self.dirty = True
        self.registered = False
        self.sweep_at = now + timedelta(minutes=5)

    def success(self, stage: Stage, now: datetime) -> None:
        self.scans[stage] = now.isoformat()
        self.dirty = True

    def observe(
        self, page: ScanPage, now: datetime, *, complete: bool, retry: bool = False
    ) -> None:
        key = f"{SCOPE}{page.stage}.{page.session}"
        if not page.missing and key not in self.rounds:
            return
        cycle = self.rounds.setdefault(key, _Round())
        stamp = now.isoformat()
        # 建单异常时游标不会前移。重查同页时输入已变，不能保留失效的旧指纹。
        for identity in cycle.retrying.difference(page.missing, cycle.seen):
            cycle.missing.pop(identity, None)
        cycle.retrying = set(page.missing) if retry else set()
        for identity, candidate in page.missing.items():
            previous = cycle.missing.get(identity)
            first = previous["first"] if previous else stamp
            cycle.missing[identity] = {**candidate, "first": first, "last": stamp}
            if not retry:
                cycle.seen.add(identity)
        if complete:
            # 其他页上仍待核的候选不能被本页的空结果提前清掉。
            cycle.missing = {k: v for k, v in cycle.missing.items() if k in cycle.seen}
            cycle.seen.clear()
        if not cycle.missing:
            self.rounds.pop(key)
        self.changes[key] = (now, dict(cycle.missing))
        self.dirty = True

    async def _resume(self, database: Database) -> None:
        """重启先接回尚未消失的候选，不能用进程重启冒充一次成功扫描。"""
        async with database.session() as db:
            rows = await db.execute(
                select(NoticeObservation.key, NoticeObservation.data).where(
                    NoticeObservation.key.like(SCOPE + "%")
                )
            )
        for key, data in rows:
            name = key.split(".", 3)[2]
            if name not in self.periods:
                continue
            if key not in self.changes:
                self.rounds[key] = _Round(missing=data["missing"])
            elif key in self.rounds:
                for identity, item in self.rounds[key].missing.items():
                    if identity in data["missing"]:
                        item["first"] = data["missing"][identity]["first"]
            if key in self.rounds:
                self.changes[key] = self.started, dict(self.rounds[key].missing)

    async def discard_ineligible(self, database: Database, now: datetime) -> None:
        """关闭监控或退役后不再有下一页，按阶段复核遗留范围，避免长期积存。"""
        if not self.rounds:
            return
        async with asyncio.timeout(1), database.session() as db:
            for stage in self.periods:
                prefix = SCOPE + stage + "."
                stale = {
                    UUID(key.removeprefix(prefix)): key
                    for key in self.rounds
                    if key.startswith(prefix) and key not in self.changes
                }
                if not stale:
                    continue
                active = await db.scalars(_eligible(stage).where(LiveSession.id.in_(stale.keys())))
                for sid in stale.keys() - set(active):
                    key = stale[sid]
                    if key not in self.changes:
                        self.rounds.pop(key, None)
                        self.changes[key] = (now, {})
                        self.dirty = True

    async def flush(self, database: Database, now: datetime) -> None:
        if not self.dirty:
            return
        if not self.registered:
            try:
                async with asyncio.timeout(2):
                    await self._resume(database)
            except Exception as exc:
                logger.warning("处理扫描恢复失败 error=%s", type(exc).__name__)
                return
        changes = self.changes
        self.changes = {}
        self.dirty = False
        registry = {
            "worker": self.worker,
            "started": self.started.isoformat(),
            "periods": self.periods,
            "scans": dict(self.scans),
        }
        rows = []
        cleared = []
        for key, (stamp, missing) in changes.items():
            if not missing:
                cleared.append(key)
                continue
            rows.append(
                {
                    "key": key,
                    "data": {"worker": self.worker, "missing": missing},
                    "observed_at": stamp,
                }
            )
        try:
            async with asyncio.timeout(2), database.session_factory.begin() as db:
                register = insert(NoticeObservation).values(
                    key=REGISTRY, data=registry, observed_at=now
                )
                updated = await db.scalar(
                    register.on_conflict_do_update(
                        index_elements=[NoticeObservation.key],
                        set_={"observed_at": now, "data": registry},
                        where=(
                            (NoticeObservation.observed_at < now)
                            & (NoticeObservation.data["started"].astext <= registry["started"])
                        ),
                    ).returning(NoticeObservation.key)
                )
                if not updated:
                    return
                if not self.registered:
                    await db.execute(
                        delete(NoticeObservation).where(
                            NoticeObservation.key.like(SCOPE + "%"),
                            NoticeObservation.observed_at < self.started,
                        )
                    )
                if cleared:
                    await db.execute(
                        delete(NoticeObservation).where(
                            NoticeObservation.key.in_(cleared),
                            NoticeObservation.observed_at <= now,
                        )
                    )
                if rows:
                    stmt = insert(NoticeObservation).values(rows)
                    await db.execute(
                        stmt.on_conflict_do_update(
                            index_elements=[NoticeObservation.key],
                            set_={
                                "observed_at": stmt.excluded.observed_at,
                                "data": stmt.excluded.data,
                            },
                            where=NoticeObservation.observed_at < stmt.excluded.observed_at,
                        )
                    )
            self.registered = True
        except Exception as exc:
            self.dirty = True
            self.changes = {**changes, **self.changes}
            logger.warning("处理扫描证据写入失败 error=%s", type(exc).__name__)

    async def publish(self, database: Database) -> None:
        while True:
            now = datetime.now(UTC)
            if now >= self.sweep_at:
                self.sweep_at = now + timedelta(minutes=5)
                try:
                    await self.discard_ineligible(database, now)
                except Exception as exc:
                    logger.warning("处理范围复核失败 error=%s", type(exc).__name__)
            await self.flush(database, now)
            await asyncio.sleep(5)
