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
SAMPLES = f"""
WITH recent AS (
    SELECT s.id, a.platform, s.detected_at, s.started_at, s.ended_at, s.state
      FROM finintel.live_sessions s
      JOIN finintel.platform_accounts a ON a.id=s.account_id
     WHERE s.detected_at >= :'since' AND a.platform IN ('douyin','bilibili')
     ORDER BY s.detected_at DESC, s.id DESC LIMIT {LIMIT + 1}
), selected AS (
    SELECT s.*, r.id AS run_id, r.run_no
      FROM recent s LEFT JOIN finintel.recording_runs r ON r.session_id=s.id
     ORDER BY s.detected_at DESC, s.id DESC, r.run_no LIMIT {LIMIT + 1}
)
SELECT dense_rank() OVER (ORDER BY s.detected_at DESC, s.id DESC) AS sample_no,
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
QUERY = f"""
BEGIN READ ONLY;
SET LOCAL ROLE finintel_app;
SET LOCAL lock_timeout='300ms';
SET LOCAL statement_timeout='3s';
SET LOCAL max_parallel_workers_per_gather=0;
SET LOCAL TIME ZONE 'UTC';
SELECT json_build_object('time', statement_timestamp(), 'rows',
    COALESCE(json_agg(item ORDER BY item.sample_no, item.run_no), '[]'::json))
  FROM ({SAMPLES}) item;
COMMIT;
"""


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


def count(value: object, minimum: int = 0) -> int | None:
    return value if type(value) is int and minimum <= value <= 2_147_483_647 else None


def choice(value: object, allowed: set[str]) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def sample(row: dict[str, object], queried: datetime) -> dict[str, object]:
    detected = timestamp(row["detected_at"])
    number = count(row["sample_no"], 1)
    platform = choice(row["platform"], {"douyin", "bilibili"})
    if not detected or not number or not platform:
        raise ValueError
    result: dict[str, object] = {
        "本次场序": number,
        "平台": platform,
        "发现": local_time(detected),
        "实际开播": local_time(timestamp(row.get("started_at"))),
        "场次状态": choice(row.get("state"), SESSION_STATES),
        "场次结束": local_time(timestamp(row.get("ended_at"))),
        "全场已登记缺口数": count(row.get("gaps")),
        "录制运行": None,
    }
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


def snapshot(since: datetime) -> dict[str, object]:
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
        query=QUERY,
    )
    data = json.loads(raw)
    queried = timestamp(data["time"])
    rows = data["rows"]
    if not queried or not isinstance(rows, list) or len(rows) > LIMIT + 1:
        raise ValueError
    return {
        "本机查询时间": local_time(queried),
        "发现时间下限": local_time(since),
        "最大行数": LIMIT,
        "已截断": len(rows) > LIMIT,
        "说明": "按发现时间倒序，每运行一行，同场缺口数不累加。null 表示无记录或无法核实。"
        "最近成功打开可能是重连，不能据此判定首次连接或验收通过。"
        "FLV 间隔按本机收件估算，首包到达时可更新，需另查分片边界和封存缺口。"
        "在录时视频登记为 0 无法判定是否已采集画面，需封存后核对。",
        "样本": [sample(row, queried) for row in rows[:LIMIT]],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--since",
        action="append",
        required=True,
        help="发现时间下限，如 2026-12-27T08:00:00+08:00",
    )
    args, extra = parser.parse_known_args(argv)
    since = timestamp(args.since[0]) if args.since and len(args.since) == 1 else None
    if extra or since is None:
        parser.error("仅接受一个带时区的 --since 时间参数")
    try:
        report = snapshot(since)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, OverflowError):
        print("未取得有效样本，请核对本机 Docker 目标、权限和数据库。", file=sys.stderr)
        return 3
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
