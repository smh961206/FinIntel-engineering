"""在本机录制保护通过后，只读核验指定关场运行的 FLV 输入与派生时间轴。"""

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from uuid import UUID

import check_live_recovery as gate
from check_live_consistency import inventory, mismatches
from check_live_samples import timestamp
from finintel.recording import flv_continuity, flv_timeline, input_journal, rolling
from finintel.recording.input_journal import InputEvidence
from inspect_flv_timeline import inspect_timeline

ROOT = Path(__file__).resolve().parents[1]
MEDIA = ROOT / "data/finintel-demo/media"
MODULES = (flv_continuity, flv_timeline, input_journal, rolling)

# 从只读快照提取核验所需的最小证据。真实运行、已关场、已释放、无删除计划。
# 不按短编号匹配，也不猜测同一时刻的多场直播归属。
EVIDENCE = """
BEGIN READ ONLY;
SET LOCAL ROLE finintel_app;
SET LOCAL lock_timeout='300ms';
SET LOCAL statement_timeout='3s';
WITH candidates AS (
    SELECT id, account_id, state, platform_state, ended_at
      FROM finintel.live_sessions
     WHERE detected_at = :'detected'::timestamptz
     LIMIT 2
)
SELECT json_build_object('run', r.id, 'session', s.id, 'fence', r.fence,
                         'input', r.process_info->'input_capture')
  FROM candidates s JOIN finintel.recording_runs r ON r.session_id=s.id
 WHERE (SELECT count(*) FROM candidates)=1
   AND s.state='CLOSED' AND s.platform_state='OFFLINE' AND s.ended_at IS NOT NULL
   AND r.run_no=:'run_no'::integer AND r.ended_at IS NOT NULL
   AND r.state IN ('INTERRUPTED','STOPPED')
   AND r.process_info @> '{"synthetic":false,"continuous":true,"input_protocol":"FLV"}'::jsonb
   AND NOT EXISTS (SELECT 1 FROM finintel.recording_leases l
                    WHERE l.account_id=s.account_id AND l.expires_at>clock_timestamp())
   AND NOT EXISTS (SELECT 1 FROM finintel.settings
                    WHERE key='history.deleted.live.' || s.id::text);
COMMIT;
"""


def read_proof(db: str, detected: datetime, number: int) -> tuple[UUID, UUID, int, InputEvidence]:
    raw = gate.docker(
        "exec",
        "-i",
        db,
        "psql",
        "-XwAtq",
        "-v",
        "ON_ERROR_STOP=1",
        "-v",
        f"detected={detected.isoformat()}",
        "-v",
        f"run_no={number}",
        "-U",
        "postgres",
        "-d",
        "finintel",
        query=EVIDENCE,
    )
    if not raw:
        raise ValueError("没有唯一且满足条件的场次和运行")
    data = json.loads(raw)
    fence = data["fence"]
    proof = InputEvidence.from_metadata(data["input"])
    if (
        type(fence) is not int
        or fence <= 0
        or proof.media_format != "flv"
        or proof.name != input_journal.INPUT_NAME
    ):
        raise ValueError("代次或输入类型无效")
    return UUID(data["run"]), UUID(data["session"]), fence, proof


def verify_mounts() -> tuple[str, str]:
    services = inventory()
    expected = {}
    for module in MODULES:
        if not module.__file__:
            raise ValueError("找不到时间轴模块源码")
        source = Path(module.__file__).resolve(strict=True)
        if source.parent != ROOT / "backend/src/finintel/recording":
            raise ValueError("导入的时间轴模块不属于当前工作树")
        expected[f"recording/{source.stem}"] = hashlib.sha256(source.read_bytes()).hexdigest()
    for service in ("api", "collector"):
        mount = gate.docker(
            "inspect",
            "--format",
            '{{range .Mounts}}{{if eq .Destination "/data/media"}}'
            "{{.Type}} {{.RW}} {{.Source}}{{end}}{{end}}",
            services[service],
        )
        access = "false" if service == "api" else "true"
        if mount != f"bind {access} {MEDIA}" or mismatches(services[service], expected):
            raise ValueError("挂载或解析代码不一致")
    return services["api"], services["collector"]


def check(detected: datetime, number: int) -> int:
    if not gate.inspect_recording():
        return 2
    db = gate.target()
    instances = verify_mounts()
    run, session, fence, proof = read_proof(db, detected, number)
    if not gate.inspect_recording():
        return 2
    if MEDIA.resolve(strict=True) != MEDIA:
        raise ValueError("媒体根目录必须为规范路径")
    result = inspect_timeline(
        MEDIA / run.hex, run=str(run), session=str(session), fence=fence, evidence=proof
    )
    # 不持有业务锁。检查期间实例或输入证据变化时，废弃本次观察。
    if (
        gate.target() != db
        or verify_mounts() != instances
        or read_proof(db, detected, number) != (run, session, fence, proof)
    ):
        raise ValueError("检查期间运行快照已改变")
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "OK" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--detected-at", required=True, action="append")
    parser.add_argument("--run-no", required=True, type=int, action="append")
    args = parser.parse_args(argv)
    detected = timestamp(args.detected_at[0]) if len(args.detected_at) == 1 else None
    if not detected or len(args.run_no) != 1 or not 0 < args.run_no[0] <= 2_147_483_647:
        parser.error("请指定唯一的带时区发现时刻和正整数运行序号")
    try:
        return check(detected, args.run_no[0])
    except (OSError, ValueError, KeyError, AttributeError, TypeError, subprocess.SubprocessError):
        print("未能核实目标、录制保护、运行证据或媒体挂载，已停止。", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
