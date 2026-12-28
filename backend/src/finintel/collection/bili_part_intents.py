"""把已核验的 B 站清单差异转换为单 P 媒体意图，不建任务、不调用平台。"""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from finintel.ai.resources import canonical_sha256
from finintel.collection.bili_parts import BiliPartDiff, BiliVideo

type MediaTrigger = Literal["ADDED", "RESTORED", "MEDIA_CHANGED"]


@dataclass(frozen=True, slots=True)
class BiliPartIntent:
    snapshot_id: UUID
    video: BiliVideo
    cid: str
    unit_id: UUID
    trigger: MediaTrigger
    media_sha256: str | None
    workflow_version: str
    config_signature: str

    @property
    def action(self) -> Literal["RESOLVE_MEDIA", "PREPARE_MEDIA"]:
        """首次可用但缺少完整指纹时，仅允许先确定媒体版本。"""
        return "RESOLVE_MEDIA" if self.media_sha256 is None else "PREPARE_MEDIA"

    @property
    def fanout_key(self) -> str:
        """同一快照、单元及差异原因只展开一次。"""
        return canonical_sha256(
            {
                "snapshot_id": str(self.snapshot_id),
                "unit_id": str(self.unit_id),
                "change_kind": self.trigger,
            }
        )

    @property
    def input_key(self) -> str:
        """跨快照核对媒体输入。正式 Task 仍须核实精确输入并使用运行时幂等键。"""
        return canonical_sha256(
            {
                "unit_id": str(self.unit_id),
                "action": self.action,
                "media_sha256": self.media_sha256,
                "workflow_version": self.workflow_version,
                "config_signature": self.config_signature,
            }
        )


def build_bili_part_intents(
    diff: BiliPartDiff,
    *,
    snapshot_id: UUID | None,
    manifest_hash: str,
    unit_ids: Mapping[tuple[str, str], UUID],
    workflow_version: str,
    config_signature: str,
) -> tuple[BiliPartIntent, ...]:
    """消费 observe_bili_parts 的完整结果及调用方已核验的 (BV, cid) → 单元映射。

    同一单元重现不一定要处理，只有差异层选中的首次可用或确认替换才进入本批。
    映射应覆盖同一 BV 的历史单元，含已缺席的 cid。候选缺少映射即拒绝整批，
    调用方保留原差异，补全后重放。
    """
    manifest = diff.state.manifest
    if manifest_hash != manifest.manifest_hash:
        raise ValueError("分 P 差异与目标快照不匹配")
    parts = {part.cid: part for part in manifest.parts if part.availability == "AVAILABLE"}
    changes = {change.cid: change.kinds for change in diff.changes}
    if len(changes) != len(diff.changes):
        raise ValueError("分 P 差异重复")
    candidates = set(diff.media_candidates)
    if len(candidates) != len(diff.media_candidates):
        raise ValueError("分 P 候选重复")
    for cid, kinds in changes.items():
        if cid not in candidates and (
            "MEDIA_CHANGED" in kinds or ("ADDED" in kinds and cid in parts)
        ):
            raise ValueError("分 P 候选缺失")
    if not candidates:
        return ()
    if not isinstance(snapshot_id, UUID) or not snapshot_id.int:
        raise ValueError("分 P 差异缺少目标快照")
    if not workflow_version.strip() or not config_signature.strip():
        raise ValueError("分 P 处理缺少工作流版本或配置签名")

    pending = {item.cid for item in diff.state.history if item.verification_pending}
    # 未变化及缺席的 cid 不在候选中，但其内部身份仍不可复用。
    bindings = Counter(unit_ids.values())
    intents: list[BiliPartIntent] = []
    for cid in diff.media_candidates:
        part = parts.get(cid)
        if not part or cid in pending:
            raise ValueError("分 P 候选缺席、不可用或仍待核对")
        unit_id = unit_ids.get((manifest.video.bvid, cid))
        if not isinstance(unit_id, UUID) or not unit_id.int or bindings[unit_id] != 1:
            raise ValueError("分 P 单元映射缺失或冲突")
        kinds = changes.get(cid, ())
        trigger: MediaTrigger
        if "MEDIA_CHANGED" in kinds:
            if not part.media_sha256:
                raise ValueError("分 P 媒体替换缺少版本指纹")
            trigger = "MEDIA_CHANGED"
        elif "ADDED" in kinds:
            trigger = "ADDED"
        elif "RESTORED" in kinds:
            trigger = "RESTORED"
        else:
            raise ValueError("分 P 候选缺少有效处理原因")
        intents.append(
            BiliPartIntent(
                snapshot_id=snapshot_id,
                video=manifest.video,
                cid=cid,
                unit_id=unit_id,
                trigger=trigger,
                media_sha256=part.media_sha256,
                workflow_version=workflow_version,
                config_signature=config_signature,
            )
        )
    return tuple(intents)
