"""只读查看 finintel-demo 的直播样本。按发现时刻筛选，结果不能单独证明自然开播或验收通过。"""

import argparse
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import check_live_recovery as gate

LOCAL = ZoneInfo("Asia/Shanghai")
LIMIT = 30
SESSION_ORDER = "s.detected_at DESC, s.id DESC"
SESSION_STATES = {"ACTIVE", "SUSPECT_END", "FINALIZING", "CLOSED", "INTERRUPTED"}
RUN_STATES = {
    "STARTING",
    "RECORDING",
    "RECONNECT_WAIT",
    "STOPPING",
    "STOPPED",
    "FAILED",
    "INTERRUPTED",
}

# 多取一行判断截断。先限场次再限运行，不传出主键。没有运行时仍保留该场次。
RECENT = f"""
WITH recent AS (
    SELECT s.id, s.account_id, a.platform, s.detected_at, s.started_at, s.ended_at, s.state
      FROM finintel.live_sessions s
      JOIN finintel.platform_accounts a ON a.id=s.account_id
     WHERE s.detected_at >= :'since' AND a.platform IN ('douyin','bilibili')
     ORDER BY {SESSION_ORDER} LIMIT {LIMIT + 1}
)
"""
SAMPLES = (
    RECENT
    + f""", selected AS (
    SELECT s.*, r.id AS run_id, r.run_no
      FROM recent s LEFT JOIN finintel.recording_runs r ON r.session_id=s.id
     ORDER BY {SESSION_ORDER}, r.run_no LIMIT {LIMIT + 1}
)
SELECT dense_rank() OVER (ORDER BY {SESSION_ORDER}) AS sample_no,
       s.platform, s.detected_at, s.started_at, s.ended_at, s.state,
       (SELECT count(*) FROM finintel.recording_gaps g WHERE g.session_id=s.id) AS gaps,
       s.run_no, r.state AS run_state, r.started_at AS run_start, r.ended_at AS run_end,
       r.process_info->>'input_protocol' AS protocol,
       r.process_info->>'media_opened_at' AS opened,
       r.process_info->>'input_first_media_at' AS first_media,
       r.process_info->'media_attempts' AS attempts,
       r.process_info->'stream_reconnect_count' AS reconnects,
       r.process_info->'last_stream_gap_ms' AS stream_gap_ms,
       CASE WHEN r.id IS NOT NULL THEN
           (SELECT count(*) FROM finintel.media_segments m
             WHERE m.run_id=r.id AND m.track='video') END AS video,
       CASE WHEN r.id IS NOT NULL THEN
           (SELECT count(*) FROM finintel.media_segments m
             WHERE m.run_id=r.id AND m.track='audio') END AS audio
  FROM selected s LEFT JOIN finintel.recording_runs r ON r.id=s.run_id
 ORDER BY sample_no, s.run_no
"""
)
READ_ONLY = """
BEGIN READ ONLY;
SET LOCAL ROLE finintel_app;
SET LOCAL lock_timeout='300ms';
SET LOCAL statement_timeout='3s';
SET LOCAL max_parallel_workers_per_gather=0;
SET LOCAL TIME ZONE 'UTC';
SELECT json_build_object('time', statement_timestamp(), 'rows',
    COALESCE(json_agg(item ORDER BY {ordering}), '[]'::json))
  FROM ({selection}) item;
COMMIT;
"""
QUERY = READ_ONLY.format(selection=SAMPLES, ordering="item.sample_no, item.run_no")


def session_query() -> str:
    """先限场次，再分别归并运行、双轨和缺口，避免多对多连接放大计数。"""
    from finintel.db.models import RecordingRun
    from finintel.recording.retirement import recording_files_retired
    from sqlalchemy import column, select, table
    from sqlalchemy.dialects.postgresql import dialect
    from sqlalchemy.engine import Dialect

    # 复用清理和补登记端的逐运行删除清单。只隐藏场次或同场接回均不能推断全场退役。
    run = RecordingRun
    pg: type[Dialect] = dialect
    scope = (
        select(
            run.id,
            run.session_id,
            run.state,
            run.ended_at,
            recording_files_retired().label("retired"),
        )
        .where(run.session_id.in_(select(column("id")).select_from(table("recent"))))
        .compile(dialect=pg(), compile_kwargs={"literal_binds": True})
    )
    selection = (
        RECENT
        + f""", scoped AS MATERIALIZED ({scope}),
    runs AS (
        SELECT session_id, count(*) AS runs, count(*) FILTER (WHERE retired) AS retired,
               count(*) FILTER (WHERE ended_at IS NULL) AS unfinished,
               count(*) FILTER (WHERE state='FAILED') AS failed,
               count(*) FILTER (WHERE state='INTERRUPTED') AS interrupted
          FROM scoped GROUP BY session_id
    ), tracks AS (
        SELECT r.session_id, m.track, range_agg(int8range(m.start_ms,m.end_ms)) AS spans
          FROM scoped r JOIN finintel.media_segments m ON m.run_id=r.id
         WHERE NOT r.retired AND m.track IN ('video','audio')
         GROUP BY r.session_id, m.track
    ), durations AS (
        SELECT session_id,
               sum(upper(p)-lower(p)) FILTER (WHERE track='video') AS video_ms,
               sum(upper(p)-lower(p)) FILTER (WHERE track='audio') AS audio_ms
          FROM tracks CROSS JOIN LATERAL unnest(spans) AS p GROUP BY session_id
    ), gaps AS (
        SELECT g.session_id, count(*) AS gaps, count(*) FILTER (WHERE end_ms IS NULL) AS open_gaps,
               range_agg(int8range(start_ms,end_ms)) FILTER (WHERE end_ms IS NOT NULL) AS closed,
               range_agg(int8range(start_ms,end_ms)) FILTER (WHERE end_ms IS NOT NULL
                   AND reason='MEDIA_DISCONTINUITY' AND precision='PTS') AS dual
          FROM finintel.recording_gaps g JOIN recent s ON s.id=g.session_id
         GROUP BY g.session_id
    )
    SELECT row_number() OVER (ORDER BY {SESSION_ORDER}) AS sample_no,
           dense_rank() OVER (PARTITION BY s.platform ORDER BY s.account_id) AS account_no,
           s.platform,s.detected_at,s.started_at,s.ended_at,s.state,
           coalesce(r.runs,0) AS runs,coalesce(r.retired,0) AS retired,
           coalesce(r.unfinished,0) AS unfinished,coalesce(r.failed,0) AS failed,
           coalesce(r.interrupted,0) AS interrupted,coalesce(d.audio_ms,0) AS audio_ms,
           coalesce(d.video_ms,0) AS video_ms,coalesce(g.gaps,0) AS gaps,
           coalesce(g.open_gaps,0) AS open_gaps,
           coalesce((SELECT sum(upper(p)-lower(p)) FROM unnest(g.closed) p),0) AS gap_ms,
           coalesce((SELECT sum(upper(p)-lower(p)) FROM unnest(g.dual) p),0) AS dual_ms
      FROM recent s LEFT JOIN runs r ON r.session_id=s.id
      LEFT JOIN durations d ON d.session_id=s.id LEFT JOIN gaps g ON g.session_id=s.id
    """
    )
    return READ_ONLY.format(selection=selection, ordering="item.sample_no")


def timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?"
        r"(?:Z|[+-](?:(?:0[0-9]|1[0-3]):[0-5][0-9]|14:00))",
        value,
    ):
        return None
    try:
        return datetime.fromisoformat(value).astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def local_time(value: datetime | None) -> str | None:
    return value.astimezone(LOCAL).isoformat() if value else None


def count(value: object, minimum: int = 0, maximum: int = 2_147_483_647) -> int | None:
    return value if type(value) is int and minimum <= value <= maximum else None


def choice(value: object, allowed: set[str]) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def session_fields(row: dict[str, object]) -> dict[str, object]:
    detected = timestamp(row["detected_at"])
    number = count(row["sample_no"], 1)
    platform = choice(row["platform"], {"douyin", "bilibili"})
    if not detected or not number or not platform:
        raise ValueError
    return {
        "本次场序": number,
        "平台": platform,
        "发现": local_time(detected),
        "实际开播": local_time(timestamp(row.get("started_at"))),
        "场次状态": choice(row.get("state"), SESSION_STATES),
        "场次结束": local_time(timestamp(row.get("ended_at"))),
        "全场已登记缺口数": count(row.get("gaps")),
    }


def sample(row: dict[str, object], queried: datetime) -> dict[str, object]:
    result = session_fields(row)
    detected = timestamp(row["detected_at"])
    if not detected:
        raise ValueError
    result["录制运行"] = None
    if row["run_no"] is None:
        return result
    run_no = count(row["run_no"], 1)
    if not run_no:
        raise ValueError
    start = timestamp(row.get("run_start"))
    end = timestamp(row.get("run_end"))
    protocol = choice(row.get("protocol"), {"FLV", "HLS"})

    def event_time(value: object) -> datetime | None:
        at = timestamp(value)
        if not at or not start or not detected <= start <= at <= queried:
            return None
        if row.get("run_end") is not None and (not end or at > end):
            return None
        return at

    def elapsed_ms(at: datetime | None) -> float | None:
        return round((at - detected).total_seconds() * 1000, 3) if at else None

    # media_opened_at 会被同一运行的后续重连覆盖，首份媒体另有独立证据。
    opened = event_time(row.get("opened")) if protocol else None
    reconnects = count(row.get("reconnects"))
    result["录制运行"] = {
        "序号": run_no,
        "状态": choice(row.get("run_state"), RUN_STATES),
        "开始": local_time(start),
        "结束": local_time(end),
        "最近成功打开协议": protocol,
        "最近成功打开时间": local_time(opened),
        "发现至本运行最近成功打开毫秒": elapsed_ms(opened),
        "发现至本运行首份媒体毫秒": elapsed_ms(event_time(row.get("first_media"))),
        "媒体尝试次数": count(row.get("attempts")),
        "流重连次数": reconnects,
        "FLV 最近重连估算间隔毫秒": (
            count(row.get("stream_gap_ms")) if protocol == "FLV" and opened and reconnects else None
        ),
        "已登记视频分片数": count(row.get("video")),
        "已登记音频分片数": count(row.get("audio")),
    }
    return result


def session_sample(row: dict[str, object]) -> dict[str, object]:
    def number(key: str, minimum: int = 0, maximum: int = 2_147_483_647) -> int:
        value = count(row[key], minimum, maximum)
        if value is None:
            raise ValueError
        return value

    result = session_fields(row)
    runs, retired, unfinished = number("runs"), number("retired"), number("unfinished")
    video, audio = (number(key, maximum=2**63 - 1) for key in ("video_ms", "audio_ms"))
    failed, interrupted = number("failed"), number("interrupted")
    gaps, open_gaps = number("gaps"), number("open_gaps")
    gap_ms, dual_ms = (number(key, maximum=2**63 - 1) for key in ("gap_ms", "dual_ms"))
    if (
        retired + unfinished > runs
        or failed + interrupted > runs
        or open_gaps > gaps
        or dual_ms > gap_ms
        or (open_gaps == gaps and gap_ms)
        or (retired == runs and (audio or video))
        or not result["场次状态"]
        or (row.get("ended_at") is not None and not result["场次结束"])
    ):
        raise ValueError
    if unfinished or not result["场次结束"] or result["场次状态"] not in {"CLOSED", "INTERRUPTED"}:
        check = "尚未结束，不判漏录"
    elif not runs:
        check = "无运行，待核应录条件"
    elif retired == runs:
        check = "全部运行已退役"
    elif not video:
        check = "无视频登记，待核封存"
    else:
        check = "有视频登记，待核回放"
    return {
        **result,
        "平台内账号序": number("account_no", 1),
        "运行数": runs,
        "退役运行数": retired,
        "未结束运行数": unfinished,
        "中断运行数": interrupted,
        "失败运行数": failed,
        "未退役音频登记并集毫秒": audio,
        "未退役视频登记并集毫秒": video,
        "未闭合缺口数": open_gaps,
        "闭合缺口并集毫秒": gap_ms,
        "双轨实测缺口并集毫秒": dual_ms,
        "核查": check,
    }


def snapshot(since: datetime, *, by_session: bool = False) -> dict[str, object]:
    raw = gate.docker(
        "exec",
        "-i",
        gate.target(),
        "psql",
        "-XwAtq",
        "-v",
        "ON_ERROR_STOP=1",
        "-v",
        f"since={since.astimezone(UTC).isoformat()}",
        "-U",
        "postgres",
        "-d",
        "finintel",
        query=session_query() if by_session else QUERY,
    )
    data = json.loads(raw)
    queried = timestamp(data["time"])
    rows = data["rows"]
    if not queried or not isinstance(rows, list) or len(rows) > LIMIT + 1:
        raise ValueError
    report: dict[str, object] = {
        "本机查询时间": local_time(queried),
        "发现时间下限": local_time(since),
        "最大行数": LIMIT,
        "已截断": len(rows) > LIMIT,
    }
    if by_session:
        return {
            **report,
            "说明": "每场一行，序号仅本次有效。分轨时长只算未退役运行的登记区间，不证明可播。"
            "缺口按全场历史取并集，双轨实测值已含在闭合值中。无独立应录清单不能计算漏录率。",
            "样本": [session_sample(row) for row in rows[:LIMIT]],
        }
    return {
        **report,
        "说明": "按发现时间倒序，每运行一行，同场缺口数不累加。null 表示无记录或无法核实。"
        "最近成功打开可能是重连，不能据此判定首次连接或验收通过。"
        "FLV 间隔按本机收件估算，首包到达时可更新，需另查分片边界和封存缺口。"
        "在录时视频登记为 0 无法判定是否已采集画面，需封存后核对。",
        "样本": [sample(row, queried) for row in rows[:LIMIT]],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False, exit_on_error=False)
    parser.add_argument(
        "--by-session", action="count", default=0, help="按场次合并登记区间，区分退役运行与待核封存"
    )
    parser.add_argument(
        "--since",
        action="append",
        required=True,
        help="发现时间下限，如 2026-12-27T08:00:00+08:00",
    )
    message = "请提供一个带时区的 --since 时间，--by-session 最多使用一次"
    try:
        args, extra = parser.parse_known_args(argv)
    except argparse.ArgumentError:
        parser.error(message)
    since = timestamp(args.since[0]) if len(args.since) == 1 else None
    if extra or since is None or args.by_session > 1:
        parser.error(message)
    try:
        report = snapshot(since, by_session=bool(args.by_session))
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, OverflowError):
        print("未取得有效样本，请核对本机 Docker 目标、权限和数据库。", file=sys.stderr)
        return 3
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
