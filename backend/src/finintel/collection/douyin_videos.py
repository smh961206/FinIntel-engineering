"""M2-01 抖音视频离线批次。仅处理已选定且完整核验的视频，不消费作品列表分页游标。"""

from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from finintel.ai.resources import canonical_sha256
from finintel.collection.video_tasks import VideoMediaInput, VideoTaskReceipt, ensure_video_tasks


class DouyinVideo(BaseModel):
    """完整视频输入。没有可验证整份媒体指纹时不走此路径，不能拿音轨指纹补位。"""

    model_config = ConfigDict(
        frozen=True,
        strict=True,
        extra="forbid",
        hide_input_in_errors=True,
        revalidate_instances="always",
    )
    provider: Literal["douyin"]
    kind: Literal["VIDEO"]
    owner_sec_uid: str = Field(pattern=r"^\S+$")
    aweme_id: str = Field(pattern=r"^[1-9][0-9]*$")
    media_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    metadata_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


@dataclass(frozen=True, slots=True)
class DouyinCheckpoint:
    owner_sec_uid: str
    observed_at: datetime
    batch_hash: str


@dataclass(frozen=True, slots=True)
class DouyinBinding:
    status: Literal["NEW", "ACTIVE", "SUPPRESSED", "MERGED", "UNKNOWN"]
    unit_id: UUID | None
    current: DouyinVideo | None


class DouyinTransaction(Protocol):
    @property
    def current(self) -> DouyinCheckpoint | None: ...

    async def bindings(self, ids: frozenset[str]) -> Mapping[str, DouyinBinding]:
        """按平台发布 ID 锁内核对归属与历史处置，仅确认从未登记才可返回 NEW。"""
        ...

    async def append_version(self, unit_id: UUID, video: DouyinVideo) -> None: ...

    async def ensure_task(self, key: VideoMediaInput) -> VideoTaskReceipt | None:
        """复用匹配任务或在该事务内登记任务与 Outbox。"""
        ...

    async def advance(self, checkpoint: DouyinCheckpoint) -> None: ...


class DouyinStore(Protocol):
    def lock_videos(self, owner_sec_uid: str) -> AbstractAsyncContextManager[DouyinTransaction]:
        """批次、单元、任务与检查点同事务，异常必须整批回滚。"""
        ...


async def commit_douyin_videos(
    store: DouyinStore,
    *,
    owner_sec_uid: str,
    expected_ids: frozenset[str],
    videos: tuple[DouyinVideo, ...],
    observed_at: datetime,
    previous: DouyinCheckpoint | None,
    stage_contract: str,
    config_signature: str,
) -> DouyinCheckpoint:
    """expected_ids 取本批事先选定的目标，不得从成功返回的详情反推。"""
    if (
        observed_at.utcoffset() is None
        or not stage_contract.strip()
        or not config_signature.strip()
    ):
        raise ValueError("视频批次缺少时区、阶段契约或配置签名")
    batch: dict[str, DouyinVideo] = {}
    for raw in videos:
        video = DouyinVideo.model_validate(raw)
        if video.owner_sec_uid != owner_sec_uid or batch.setdefault(video.aweme_id, video) != video:
            raise ValueError("视频作者不符或同一发布的详情冲突")
    if not batch or batch.keys() != expected_ids:
        raise ValueError("视频批次不完整或目标不符")
    checkpoint = DouyinCheckpoint(
        owner_sec_uid,
        observed_at.astimezone(UTC),
        canonical_sha256({key: item.model_dump(mode="json") for key, item in batch.items()}),
    )
    async with store.lock_videos(owner_sec_uid) as tx:
        prior = tx.current
        if prior == checkpoint:
            return prior
        if prior != previous or (
            prior
            and (
                prior.owner_sec_uid != owner_sec_uid or checkpoint.observed_at <= prior.observed_at
            )
        ):
            raise ValueError("视频批次检查点已变化、过期或归属不符")
        bindings = await tx.bindings(expected_ids)
        units: set[UUID] = set()
        tasks: list[VideoMediaInput] = []
        for aweme_id, video in batch.items():
            binding = bindings.get(aweme_id)
            if binding == DouyinBinding("NEW", None, None):
                unit_id = uuid4()
                old = None
            elif (
                binding
                and binding.status == "ACTIVE"
                and binding.unit_id
                and binding.unit_id.int
                and binding.current
                and binding.current.owner_sec_uid == owner_sec_uid
                and binding.current.aweme_id == aweme_id
            ):
                unit_id = binding.unit_id
                old = DouyinVideo.model_validate(binding.current)
            else:
                raise ValueError("视频来源受保护、已归并或身份不符")
            if unit_id in units:
                raise ValueError("独立视频错误共享内容单元")
            units.add(unit_id)
            if old != video:
                await tx.append_version(unit_id, video)
            if not old or old.media_sha256 != video.media_sha256:
                tasks.append(
                    VideoMediaInput(unit_id, video.media_sha256, stage_contract, config_signature)
                )
        await ensure_video_tasks(tx.ensure_task, tasks)
        await tx.advance(checkpoint)
    return checkpoint
