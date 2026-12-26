"""主 Worker 的扫描证据。只传调度结论，不重读媒体或复制模型输入。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.dialects.postgresql import insert

from finintel.db.models import LiveSession, NoticeObservation
from finintel.live_policy import STAGES, Stage, _eligible
from finintel.task_stages import task_stage

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from finintel.db.models import RecordingRun
    from finintel.db.session import Database
    from finintel.runtime.service import TaskDraft

logger = logging.getLogger(__name__)
REGISTRY = "pipeline.registry"
SCOPE = "pipeline.scope."
_AUDIO = "audio."


def audio_identity(run: UUID, digest: object) -> str:
    # 损坏的清单字段也不能向通知携带任意原始值。
    value = digest if isinstance(digest, str) else ""
    return f"{_AUDIO}{run}.{hashlib.sha256(value.encode()).hexdigest()}"


@dataclass
class ScanPage:
    stage: Stage
    session: UUID
    missing: dict[str, dict[str, str]] = field(default_factory=dict)
    reads: set[UUID] = field(default_factory=set)
    unverified: set[str] = field(default_factory=set)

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
def observe_audio_read(run: RecordingRun) -> Iterator[None]:
    """只在读取清单或源片的边界记录输入故障。前序录制按自身归属登记。"""
    page = _current.get()
    if page is None or page.stage != "asr":
        yield
        return
    page.reads.add(run.id)
    try:
        yield
    except (OSError, ValueError, LookupError, TypeError, AttributeError):
        key = audio_identity(run.id, run.process_info.get("manifest_sha256"))
        page.missing[key] = {"run": str(run.id)}
        raise


def audio_dispatch_failed(run: UUID, digest: str | None, error: Exception) -> None:
    page = _current.get()
    if page is None or page.stage != "asr":
        return
    key = audio_identity(run, digest)
    if (
        isinstance(error, FileNotFoundError)
        and run not in page.reads
        and not any(item.get("run") == str(run) for item in page.missing.values())
    ):
        # 输入目录在开始读取前已缺失。读过清单后的解码器、供应商和建单错误不走这里。
        page.missing[key] = {"run": str(run)}
    elif key not in page.missing and run not in page.reads:
        # 前序运行尚未完成等正常等待，不能当成已复核成功或一次新的输入故障。
        page.unverified.add(key)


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
        self.enabled: dict[Stage, str] = {}
        self.rounds: dict[str, _Round] = {}
        # 首次登记与扫描并行，保存已经扫完的范围及其中暂时无法复核的录制。
        self.completed: dict[str, set[str]] = {}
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
        if complete and not self.registered:
            self.completed[key] = page.unverified
        if not page.missing and key not in self.rounds:
            return
        cycle = self.rounds.setdefault(key, _Round())
        cycle.seen.update(page.unverified.intersection(cycle.missing))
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

    async def _resume(self, db: AsyncSession) -> None:
        """与代次切换同事务读取，同阶段同周期继承扫描时钟，不把重启当成功。"""
        previous = await db.get(NoticeObservation, REGISTRY, with_for_update=True)
        if not previous:
            return
        old = previous.data
        for stage, period in self.periods.items():
            if old["periods"].get(stage) != period:
                continue
            self.enabled[stage] = old.get("enabled", {}).get(stage, old["started"])
            if stage in old["scans"]:
                self.scans.setdefault(stage, old["scans"][stage])

        rows = await db.execute(
            select(NoticeObservation.key, NoticeObservation.data).where(
                NoticeObservation.key.like(SCOPE + "%"),
                NoticeObservation.data["worker"].astext == old["worker"],
            )
        )
        for key, data in rows:
            if key.split(".", 3)[2] not in self.enabled:
                continue
            missing = {**data["missing"], **data.get("audio", {})}
            if key in self.completed:
                outstanding = self.completed[key]
                current = self.rounds.get(key)
                missing = {
                    k: v
                    for k, v in missing.items()
                    if k in outstanding or (current and k in current.missing)
                }
            if not missing:
                continue
            cycle = self.rounds.setdefault(key, _Round())
            for identity, item in missing.items():
                if identity in cycle.missing:
                    cycle.missing[identity]["first"] = item["first"]
                else:
                    cycle.missing[identity] = item
            self.changes[key] = self.started, dict(cycle.missing)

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
        changes: dict[str, tuple[datetime, dict[str, Any]]] = {}
        try:
            async with asyncio.timeout(2), database.session_factory.begin() as db:
                if not self.registered:
                    await self._resume(db)
                changes = self.changes
                self.changes = {}
                self.dirty = False
                registry = {
                    "worker": self.worker,
                    "started": self.started.isoformat(),
                    "periods": self.periods,
                    "enabled": dict(self.enabled),
                    "scans": dict(self.scans),
                }
                rows = []
                cleared = []
                for key, (stamp, missing) in changes.items():
                    if not missing:
                        cleared.append(key)
                        continue
                    # 旧巡检仍可读取 missing，不会把输入故障当成缺单。
                    audio = {k: v for k, v in missing.items() if k.startswith(_AUDIO)}
                    tasks = {k: v for k, v in missing.items() if k not in audio}
                    rows.append(
                        {
                            "key": key,
                            "data": {"worker": self.worker, "missing": tasks, "audio": audio},
                            "observed_at": stamp,
                        }
                    )
                register = insert(NoticeObservation).values(
                    key=REGISTRY, data=registry, observed_at=now
                )
                updated = await db.scalar(
                    register.on_conflict_do_update(
                        index_elements=[NoticeObservation.key],
                        set_={"observed_at": now, "data": registry},
                        where=or_(
                            NoticeObservation.data["started"].astext < self.started.isoformat(),
                            and_(
                                NoticeObservation.data["worker"].astext == self.worker,
                                NoticeObservation.observed_at < now,
                            ),
                        ),
                    ).returning(NoticeObservation.key)
                )
                if not updated:
                    return
                if not self.registered:
                    await db.execute(
                        delete(NoticeObservation).where(
                            NoticeObservation.key.like(SCOPE + "%"),
                            NoticeObservation.data["worker"].astext != self.worker,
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
            self.completed.clear()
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
