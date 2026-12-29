"""音频补投、重启复核和关场共用的录制判定。"""

from collections.abc import Mapping

from sqlalchemy import ColumnElement, Text, and_, func, or_

from finintel.db.models import RecordingRun


def confirmed_audio_clause() -> ColumnElement[bool]:
    """与 Python 检查使用相同的 JSON 类型，避免 PG 强制转换字符串布尔值。"""
    info = RecordingRun.process_info
    digest = info["manifest_sha256"]
    review = info["audio_review_v1"]
    extent = func.coalesce(info["recovered_video_end_ms"], info["last_end_ms"])
    return func.coalesce(
        and_(
            func.jsonb_typeof(info["audio_dispatch_complete"]) == "boolean",
            info["audio_dispatch_complete"].astext == "true",
            func.jsonb_typeof(digest) == "string",
            digest.astext != "",
            info["audio_dispatch_sha256"] == digest,
            or_(
                review.is_(None),
                and_(
                    review["state"].astext.in_(FINAL_STATES),
                    review["manifest"] == digest,
                    func.jsonb_typeof(review["end_ms"]) == "number",
                    review["end_ms"].astext.regexp_match("^[0-9]+$"),
                    # JSONB 数字比较把 3200.0 和 3200 视作相同。两侧均须是整数毫秒。
                    func.jsonb_typeof(extent) == "number",
                    review["end_ms"].astext == extent.cast(Text),
                ),
            ),
        ),
        False,
    )


FINAL_STATES = ("CHECKED", "APPENDED", "UNVERIFIED", "FROZEN", "SUPERSEDED")


def audio_dispatch_confirmed(process_info: Mapping[str, object]) -> bool:
    if not spool_confirmed(process_info):
        return False
    if "audio_review_v1" not in process_info:
        return True
    review = process_info["audio_review_v1"]
    return bool(
        isinstance(review, dict)
        and review.get("state") in FINAL_STATES
        and review.get("manifest") == process_info["manifest_sha256"]
        and type(review.get("end_ms")) is int
        and review["end_ms"] >= 0
        and type(process_info.get("recovered_video_end_ms", process_info.get("last_end_ms"))) is int
        and review["end_ms"]
        == process_info.get("recovered_video_end_ms", process_info.get("last_end_ms"))
    )


def spool_confirmed(process_info: Mapping[str, object]) -> bool:
    """完成标记必须对应仍在使用的清单；旧布尔值不能证明尾片已登记。"""
    digest = process_info.get("manifest_sha256")
    return (
        process_info.get("audio_dispatch_complete") is True
        and isinstance(digest, str)
        and bool(digest)
        and process_info.get("audio_dispatch_sha256") == digest
    )
