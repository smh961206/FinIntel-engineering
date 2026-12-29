"""M2-01 单个 BV 的离线复查。只推进该投稿的成功检查点，不触碰列表分页或直播游标。"""

from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID, uuid4

from finintel.collection.bili_part_intents import BiliPartIntent, build_bili_part_intents
from finintel.collection.bili_parts import (
    BiliManifest,
    BiliManifestPage,
    BiliPartState,
    BiliVideo,
    PartChange,
    assemble_bili_pages,
    observe_bili_parts,
)
from finintel.collection.video_tasks import VideoMediaInput, VideoTaskReceipt, ensure_video_tasks

BiliMediaInput = VideoMediaInput
BiliTaskReceipt = VideoTaskReceipt

# 整份清单必须由适配器独立核实总数与完整性。分批返回时先统一验页。
type BiliDetail = BiliManifest | tuple[BiliManifestPage, ...]


@dataclass(frozen=True, slots=True)
class BiliCheckpoint:
    state: BiliPartState
    # 包括暂时消失的 cid。历史映射缺失时禁止按当前 P 号猜测或重建。
    units: tuple[tuple[str, UUID], ...]

    def __post_init__(self) -> None:
        ids = dict(self.units)
        if (
            len(ids) != len(self.units)
            or ids.keys() != {item.cid for item in self.state.history}
            or len(set(ids.values())) != len(ids)
            or any(not isinstance(uid, UUID) or not uid.int for uid in ids.values())
        ):
            raise ValueError("分 P 历史身份映射缺失或冲突")


@dataclass(frozen=True, slots=True)
class BiliUnitBinding:
    """锁内读取的真实来源及历史处置。未查明时不能推断为新单元。"""

    video: BiliVideo
    cid: str
    unit_id: UUID | None
    status: Literal["NEW", "ACTIVE", "SUPPRESSED", "MERGED", "UNKNOWN"]


class BiliRefreshTransaction(Protocol):
    """同一 BV 锁内读写。异常必须整笔回滚，禁止独立提交任务或在此下载媒体。"""

    @property
    def current(self) -> BiliCheckpoint | None: ...

    async def unit_bindings(self, cids: frozenset[str]) -> Mapping[str, BiliUnitBinding]:
        """独立核对历史来源、屏蔽和人工归并。仅证明确实从未登记才返回 NEW。"""
        ...

    async def append_version(
        self, snapshot_id: UUID, snapshot: BiliCheckpoint, changes: tuple[PartChange, ...]
    ) -> None: ...

    async def ensure_task(
        self, key: BiliMediaInput, intent: BiliPartIntent
    ) -> BiliTaskReceipt | None:
        """按完整输入复用已有业务任务或同事务登记任务与 Outbox。无有效回执返回 None。"""
        ...

    async def advance(self, checkpoint: BiliCheckpoint) -> None: ...


class BiliRefreshStore(Protocol):
    def lock_video(self, target: BiliVideo) -> AbstractAsyncContextManager[BiliRefreshTransaction]:
        """按平台和 BV 串行，核对账号归属。进入后读取最新成功检查点。"""
        ...


async def refresh_bili_video(
    target: BiliVideo,
    *,
    expected_success_at: datetime | None,
    read_detail: Callable[[BiliVideo], Awaitable[tuple[BiliDetail, datetime]]],
    store: BiliRefreshStore,
    stage_contract: str,
    config_signature: str,
) -> BiliCheckpoint:
    """直接复查已知 BV。仅明确纳入采集的首次发现传 None，不用于首次启用时回溯历史。

    调用方负责授权、租约、限流及调度。读取失败向上传递，不将异常解释为空清单。
    expected_success_at 取发起复查时的检查点，防止迟到的结果仅凭返回时间覆盖新版本。
    """
    if expected_success_at is not None and expected_success_at.utcoffset() is None:
        raise ValueError("复查检查点缺少时区")
    if not stage_contract.strip() or not config_signature.strip():
        raise ValueError("分 P 任务缺少阶段契约或配置签名")
    target = BiliVideo.model_validate(target)
    result, observed_at = await read_detail(target)
    detail = assemble_bili_pages(target, result) if isinstance(result, tuple) else result
    async with store.lock_video(target) as tx:
        prior = tx.current
        previous = prior.state if prior else None
        diff = observe_bili_parts(target, detail, previous=previous, observed_at=observed_at)
        if prior and diff.state == prior.state:
            # 已提交后丢失回执，同一份观测可直接返回，不再次写入。
            return prior
        if (previous.last_success_at if previous else None) != expected_success_at:
            raise ValueError("复查检查点已变化或缺失")

        units = dict(prior.units) if prior else {}
        # 即使只刷新时间或新增一个 P，也要复核快照内未改变的来源映射。
        # 处置未变的历史来源不重建，变化或消失的来源须允许写入。
        affected = frozenset(change.cid for change in diff.changes)
        included = affected.union(part.cid for part in diff.state.manifest.parts)
        bindings = await tx.unit_bindings(included)
        for cid in included:
            binding = bindings.get(cid)
            if (
                binding is None
                or binding.video != target
                or binding.cid != cid
                or binding.unit_id != units.get(cid)
                or (cid not in units and binding.status != "NEW")
                or (cid in units and binding.status in ("NEW", "UNKNOWN"))
                or (cid in affected and binding.status in ("MERGED", "SUPPRESSED"))
            ):
                raise ValueError("分 P 来源受保护、已归并或身份不符")
        for change in diff.changes:
            if "ADDED" in change.kinds:
                units[change.cid] = uuid4()
        checkpoint = BiliCheckpoint(diff.state, tuple(units.items()))
        if diff.changes:
            snapshot_id = uuid4()
            await tx.append_version(snapshot_id, checkpoint, diff.changes)
            intents = build_bili_part_intents(
                diff,
                snapshot_id=snapshot_id,
                manifest_hash=checkpoint.state.manifest.manifest_hash,
                unit_ids={(target.bvid, cid): uid for cid, uid in units.items()},
                workflow_version=stage_contract,
                config_signature=config_signature,
            )
            # 快照内展开和跨快照的任务复用分开核对。任务回执仍按完整输入验证。
            by_input = {
                BiliMediaInput(i.unit_id, i.media_sha256, stage_contract, config_signature): i
                for i in intents
            }

            async def register(key: BiliMediaInput) -> BiliTaskReceipt | None:
                return await tx.ensure_task(key, by_input[key])

            await ensure_video_tasks(register, by_input)
        await tx.advance(checkpoint)
    return checkpoint
