"""B 站投稿的分 P 清单与增量差异（ADR-037）。只接收已授权、归一化的详情。"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from finintel.ai.resources import canonical_sha256


class _Value(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        hide_input_in_errors=True,
        revalidate_instances="always",
    )


class BiliVideo(_Value):
    """BV 对应发布容器。作者 UID 用于核对目标归属。"""

    bvid: str = Field(pattern=r"^BV[A-Za-z0-9]+$")
    owner_mid: str = Field(pattern=r"^[1-9][0-9]*$")


class BiliPart(_Value):
    cid: str = Field(pattern=r"^[1-9][0-9]*$")
    observed_part_no: int = Field(gt=0)
    availability: Literal["AVAILABLE", "UNAVAILABLE", "UNKNOWN"]
    title: str | None = None
    duration_ms: int | None = Field(default=None, ge=0)
    size_bytes: int | None = Field(default=None, ge=0)
    # 只接受可比较的完整媒体指纹。时长、大小、音轨或签名地址均不能充当它。
    media_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @field_validator("title")
    @classmethod
    def normalize_title(cls, title: str | None) -> str | None:
        if title is None:
            return None
        if "\x00" in title:
            raise ValueError("分 P 标题无效")
        return title.strip() or None

    @property
    def media_identity(self) -> tuple[int | None, int | None, str | None]:
        return self.duration_ms, self.size_bytes, self.media_sha256


class BiliManifest(_Value):
    """完整性由适配器明确声明。part_count 取详情声明的总数，不能用解析结果数代填。"""

    provider: Literal["bilibili"]
    kind: Literal["VIDEO"]
    video: BiliVideo
    complete: bool
    part_count: int = Field(gt=0)
    parts: tuple[BiliPart, ...]

    @model_validator(mode="after")
    def check_parts(self) -> Self:
        if not self.complete or len(self.parts) != self.part_count:
            raise ValueError("分 P 清单不完整")
        if len({part.cid for part in self.parts}) != self.part_count:
            raise ValueError("分 P 标识重复")
        if any(part.observed_part_no != i for i, part in enumerate(self.parts, start=1)):
            raise ValueError("分 P 顺序与序号冲突")
        return self

    @property
    def manifest_hash(self) -> str:
        return canonical_sha256({"schema": "bili-parts.v1", **self.model_dump(mode="json")})


class BiliManifestPage(_Value):
    """归一化的单页证据。总数来自独立声明，序号为全局位置，不能按解析结果补齐。"""

    provider: Literal["bilibili"]
    kind: Literal["VIDEO"]
    video: BiliVideo
    declared_total: int = Field(gt=0)
    has_more: bool
    parts: tuple[BiliPart, ...] = Field(min_length=1)
    source_revision: str | None = None


def assemble_bili_pages(target: BiliVideo, pages: tuple[BiliManifestPage, ...]) -> BiliManifest:
    """仅拼接能证明同一清单的页，不推断平台能力或请求下一页。"""
    if not pages:
        raise ValueError("分 P 清单缺页")
    first = BiliManifestPage.model_validate(pages[0])
    if len(pages) > 1 and not (first.source_revision or "").strip():
        raise ValueError("跨页分 P 清单缺少可核对的来源版本")
    parts: list[BiliPart] = []
    for index, raw in enumerate(pages):
        page = BiliManifestPage.model_validate(raw)
        if (
            page.video != target
            or page.declared_total != first.declared_total
            or page.source_revision != first.source_revision
        ):
            raise ValueError("分 P 分页目标、总数或来源版本冲突")
        if page.has_more != (index + 1 < len(pages)):
            raise ValueError("分 P 分页未结束或末页后仍有数据")
        parts.extend(page.parts)
    # 共用完整清单校验，跨页重复 cid、序号跳跃、调序和截断必须整体失败。
    return BiliManifest(
        provider=first.provider,
        kind=first.kind,
        video=first.video,
        complete=True,
        part_count=first.declared_total,
        parts=tuple(parts),
    )


class PartHistory(_Value):
    """每个曾见 cid 留一条对照记录，跨缺席和弱线索保留上次可比的媒体输入。"""

    cid: str = Field(pattern=r"^[1-9][0-9]*$")
    reference: BiliPart | None = None
    pending: BiliPart | None = None

    @property
    def verification_pending(self) -> bool:
        return self.pending is not None

    @property
    def comparable_sha256(self) -> str | None:
        if self.reference and self.reference.media_sha256:
            return self.reference.media_sha256
        return self.pending.media_sha256 if self.pending else None

    @model_validator(mode="after")
    def check_reference(self) -> Self:
        if self.pending and not self.reference:
            raise ValueError("待核对的分 P 缺少原始对照")
        for part in (self.reference, self.pending):
            if part and (part.cid != self.cid or part.availability != "AVAILABLE"):
                raise ValueError("分 P 媒体对照与历史身份不符")
        return self


class BiliPartState(_Value):
    manifest: BiliManifest
    last_success_at: AwareDatetime
    history: tuple[PartHistory, ...]

    @model_validator(mode="after")
    def check_history(self) -> Self:
        known = {item.cid: item for item in self.history}
        if len(known) != len(self.history):
            raise ValueError("分 P 历史身份重复")
        for part in self.manifest.parts:
            item = known.get(part.cid)
            if item is None:
                raise ValueError("分 P 历史缺少当前清单的对照")
            if part.availability != "AVAILABLE":
                continue
            if (
                not item.reference
                or (not item.pending and item.reference.media_identity != part.media_identity)
                or (part.media_sha256 and item.comparable_sha256 != part.media_sha256)
            ):
                raise ValueError("分 P 媒体对照与当前清单不符")
        return self


type ChangeKind = Literal[
    "ADDED",
    "TITLE_CHANGED",
    "REORDERED",
    "UNAVAILABLE",
    "UNKNOWN",
    "RESTORED",
    "MEDIA_CHANGED",
    "MEDIA_HINT_CHANGED",
    "UNVERIFIED_MEDIA_CHANGE",
]


@dataclass(frozen=True, slots=True)
class PartChange:
    cid: str
    kinds: tuple[ChangeKind, ...]


@dataclass(frozen=True, slots=True)
class BiliPartDiff:
    state: BiliPartState
    changes: tuple[PartChange, ...]
    # 仅为本次差异中需处理的分 P 候选。任务和输入版本的持久幂等由调用层负责。
    media_candidates: tuple[str, ...]


def _compare_media(
    history: PartHistory, part: BiliPart, *, restored: bool
) -> tuple[PartHistory, ChangeKind | None, bool]:
    if part.availability != "AVAILABLE":
        return history, None, False
    reference = history.reference
    if reference is None:
        return PartHistory(cid=part.cid, reference=part), None, True
    # 首次取得指纹无法证明旧输入已变，但下一次可靠指纹可以与这一次比较。
    prior_hash = history.comparable_sha256
    if prior_hash and part.media_sha256:
        if prior_hash != part.media_sha256:
            return PartHistory(cid=part.cid, reference=part), "MEDIA_CHANGED", True
        if reference.media_sha256:
            return PartHistory(cid=part.cid, reference=part), None, False
        return history, None, False
    if restored or reference.media_identity != part.media_identity:
        kind: ChangeKind | None = (
            None if history.verification_pending else "UNVERIFIED_MEDIA_CHANGE"
        )
        pending = part if part.media_sha256 else history.pending or part
        return PartHistory(cid=part.cid, reference=reference, pending=pending), kind, False
    return history, None, False


def observe_bili_parts(
    target: BiliVideo,
    detail: BiliManifest,
    *,
    previous: BiliPartState | None,
    observed_at: datetime,
) -> BiliPartDiff:
    """首次发现与已知 BV 复查共用。已知 BV 必须传此前成功状态，无需再次出现在列表。

    调用前由采集方确认本次同步范围。异常不产生新状态，调用方保留原检查点。
    """
    detail = BiliManifest.model_validate(detail)
    if previous:
        previous = BiliPartState.model_validate(previous)
    if target != detail.video or (previous and previous.manifest.video != target):
        raise ValueError("投稿或作者与复查目标不符")
    if observed_at.utcoffset() is None:
        raise ValueError("观测时间缺少时区")
    observed_at = observed_at.astimezone(UTC)
    if previous:
        if observed_at < previous.last_success_at:
            raise ValueError("分 P 观测已过期")
        if previous.manifest.manifest_hash == detail.manifest_hash:
            same = previous.model_copy(update={"last_success_at": observed_at})
            return BiliPartDiff(same, (), ())
        if observed_at == previous.last_success_at:
            raise ValueError("同一观测时间的分 P 清单冲突")

    remaining = {p.cid: p for p in previous.manifest.parts} if previous else {}
    history = {item.cid: item for item in previous.history} if previous else {}
    changes: list[PartChange] = []
    candidates: list[str] = []
    for part in detail.parts:
        cid = part.cid
        before = remaining.pop(cid, None)
        known = history.get(cid)
        kinds: list[ChangeKind] = []
        if known is None:
            kinds.append("ADDED")
        if before:
            if before.title != part.title:
                kinds.append("TITLE_CHANGED")
            if before.observed_part_no != part.observed_part_no:
                kinds.append("REORDERED")
        if before is None or before.availability != part.availability:
            if part.availability != "AVAILABLE":
                kinds.append(part.availability)
            elif known:
                kinds.append("RESTORED")
        history[cid], media_change, candidate = _compare_media(
            known or PartHistory(cid=cid), part, restored="RESTORED" in kinds
        )
        if media_change:
            kinds.append(media_change)
        elif before and before.media_identity != part.media_identity:
            kinds.append("MEDIA_HINT_CHANGED")
        if candidate:
            candidates.append(cid)
        if kinds:
            changes.append(PartChange(cid, tuple(kinds)))

    # 清单缺席只改变当前可用性，历史引用仍可用同一 BV、cid 找回。
    changes.extend(PartChange(cid, ("UNAVAILABLE",)) for cid in remaining)
    state = BiliPartState(
        manifest=detail, last_success_at=observed_at, history=tuple(history.values())
    )
    return BiliPartDiff(state, tuple(changes), tuple(candidates))
