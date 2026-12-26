"""音频补投、重启复核和关场共用的录制判定。"""

from collections.abc import Mapping

from sqlalchemy import ColumnElement, and_, func

from finintel.db.models import RecordingRun


def confirmed_audio_clause() -> ColumnElement[bool]:
    """与 Python 检查使用相同的 JSON 类型，避免 PG 强制转换字符串布尔值。"""
    info = RecordingRun.process_info
    digest = info["manifest_sha256"]
    return func.coalesce(
        and_(
            func.jsonb_typeof(info["audio_dispatch_complete"]) == "boolean",
            info["audio_dispatch_complete"].astext == "true",
            func.jsonb_typeof(digest) == "string",
            digest.astext != "",
            info["audio_dispatch_sha256"] == digest,
        ),
        False,
    )


def audio_dispatch_confirmed(process_info: Mapping[str, object]) -> bool:
    """完成标记必须对应仍在使用的清单；旧布尔值不能证明尾片已登记。"""
    digest = process_info.get("manifest_sha256")
    return (
        process_info.get("audio_dispatch_complete") is True
        and isinstance(digest, str)
        and bool(digest)
        and process_info.get("audio_dispatch_sha256") == digest
    )
