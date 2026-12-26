"""音频补投、重启复核和关场共用的录制判定。"""

from collections.abc import Mapping

from sqlalchemy import ColumnElement, Text, and_, cast, func, select
from sqlalchemy.dialects.postgresql import JSONPATH

from finintel.db.models import RecordingRun, Setting


def recording_files_retired() -> ColumnElement[bool]:
    """只认 ADR-098 删除时冻结的目录。接回后同场的新录制仍须复核。"""
    directories = Setting.value["recording_run_directories"]
    run_hex = func.replace(cast(RecordingRun.id, Text), "-", "")
    # 与清理器一样拒绝损坏的清单，避免由部分匹配掩盖实际缺失。
    invalid = '$[*] ? (@.type() != "string" || !(@ like_regex "^[0-9a-f]{32}$"))'
    plan = (
        select(Setting.id)
        .where(
            Setting.key == "history.deleted.live." + cast(RecordingRun.session_id, Text),
            Setting.value.contains({"delete_recording_files": True}),
            func.jsonb_typeof(directories) == "array",
            directories.bool_op("?")(run_hex),
            ~func.jsonb_path_exists(directories, cast(invalid, JSONPATH)),
        )
        .correlate(RecordingRun)
    )
    return and_(RecordingRun.ended_at.is_not(None), plan.exists())


def audio_dispatch_confirmed(process_info: Mapping[str, object]) -> bool:
    """完成标记必须对应仍在使用的清单；旧布尔值不能证明尾片已登记。"""
    digest = process_info.get("manifest_sha256")
    return (
        process_info.get("audio_dispatch_complete") is True
        and isinstance(digest, str)
        and bool(digest)
        and process_info.get("audio_dispatch_sha256") == digest
    )
