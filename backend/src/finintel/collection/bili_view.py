"""M2-01 普通 BV 详情的离线适配。仅接收会话内读取的本次观测，不发起网络请求。"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from finintel.auth.platform_sessions import SessionBlocked, SessionLease
from finintel.auth.poll_errors import Limited
from finintel.collection.bili_parts import BiliManifest, BiliPart, BiliVideo
from finintel.collection.publication_poll import PublicationPoll
from finintel.db.models import PlatformAccount


class _Fields(BaseModel):
    # 原始响应可能还有封面、地址等字段。只投影本阶段所需内容。
    model_config = ConfigDict(strict=True, extra="ignore", hide_input_in_errors=True)


class _Owner(_Fields):
    mid: int | str


class _Page(_Fields):
    cid: int | str
    page: int
    part: str | None = None
    duration: int | None = Field(default=None, ge=0)


class _Rights(_Fields):
    is_stein_gate: int = 0


class _Detail(_Fields):
    bvid: str
    owner: _Owner
    videos: int = Field(gt=0)
    pages: list[_Page]
    state: int
    redirect_url: str | None = None
    forward: int = 0
    rights: _Rights | None = None


@dataclass(frozen=True, slots=True)
class BiliViewObservation:
    """可用性须由同次授权读取独立核实。详情中存在 cid 本身不证明媒体可用。"""

    observed_at: datetime
    payload: object = field(repr=False)
    availability: Mapping[tuple[BiliVideo, str], Literal["AVAILABLE", "UNAVAILABLE", "UNKNOWN"]] = (
        field(repr=False)
    )


def normalize_bili_view(target: BiliVideo, observation: BiliViewObservation) -> BiliManifest:
    """只接收成功的单份普通视频详情。保留来源顺序，不由实收数量推算总数。"""
    target = BiliVideo.model_validate(target)
    body = observation.payload
    if not isinstance(body, dict) or type(body.get("code")) is not int:
        raise ValueError("视频详情未成功返回")
    code = body["code"]
    if code in (-412, -509):
        raise Limited
    if code == -101:
        raise SessionBlocked("EXPIRED", platform="bilibili")
    if code != 0:
        raise ValueError("视频详情未成功返回")
    if observation.observed_at.utcoffset() is None:
        raise ValueError("观测时间缺少时区")
    try:
        detail = _Detail.model_validate(body.get("data"))
    except ValidationError:
        raise ValueError("视频详情结构缺失或字段无效") from None
    if detail.bvid != target.bvid or str(detail.owner.mid) != target.owner_mid:
        raise ValueError("投稿或作者与复查目标不符")
    if (
        detail.state
        or detail.redirect_url
        or detail.forward
        or (detail.rights and detail.rights.is_stein_gate)
    ):
        raise ValueError("当前响应不支持按普通视频清单归一化")
    if len(detail.pages) != detail.videos:
        raise ValueError("分 P 清单不完整")
    parts = []
    for page in detail.pages:
        cid = str(page.cid)
        status = observation.availability.get((target, cid))
        if status is None:
            raise ValueError("分 P 缺少本次可用性核对结果")
        parts.append(
            BiliPart(
                cid=cid,
                observed_part_no=page.page,
                title=page.part,
                duration_ms=None if page.duration is None else page.duration * 1000,
                availability=status,
            )
        )
    return BiliManifest(
        provider="bilibili",
        kind="VIDEO",
        video=target,
        complete=True,
        part_count=detail.videos,
        parts=tuple(parts),
    )


async def read_bili_view(
    target: BiliVideo,
    *,
    account: PlatformAccount,
    poll: PublicationPoll,
    lease: SessionLease,
    fetch: Callable[[bytes, BiliVideo], Awaitable[BiliViewObservation]],
) -> tuple[BiliManifest, datetime]:
    """供 refresh_bili_video 的 read_detail 使用。授权、限频和账号变更异常原样上抛。"""
    target = BiliVideo.model_validate(target)
    if account.platform != "bilibili" or account.external_uid != target.owner_mid:
        raise ValueError("投稿与监听账号不符")

    async def read(state: bytes) -> tuple[BiliManifest, datetime]:
        # 业务错误码也须在调度机会内解释，确保限频落盘、失效租约撤销。
        observation = await fetch(state, target)
        return normalize_bili_view(target, observation), observation.observed_at

    return await poll.read_page(account, "bili_video", lease, read)
