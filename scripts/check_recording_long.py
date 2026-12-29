"""仅供 test_m1_pipeline.sh 的录制回收专项使用。守护临时 PG 的媒体测试进程组。"""

import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def main() -> int:
    port = os.getenv("M101_TEST_PORT", "")
    if (
        not port.isdigit()
        or port != os.getenv("PGPORT")
        or os.getenv("PGHOST") != "127.0.0.1"
        or os.getenv("M004_APP_ASYNC_DSN")
        != f"postgresql+psycopg://finintel_app@127.0.0.1:{port}/finintel"
    ):
        raise RuntimeError("须通过临时 PG 专项启动")
    suite = {
        "--recording-long": ["recording_long.py::test_long_recording[large]"],
        "--recording-hours": ["recording_long.py::test_long_recording[hours]"],
        "--recording-reclaim": ["test_envelope_store.py", "test_recording_reclaim.py"],
        "--recording-closeout": ["test_replica_scheduler.py"],
        "--recording-deep-long": ["recording_deep.py::test_scheduler_long[large]"],
        "--recording-deep-hours": ["recording_deep.py::test_scheduler_long[hours]"],
    }[sys.argv[1]]
    common = subprocess.check_output(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], text=True
    )
    root = Path(common.strip()).resolve(strict=True).parent
    gate = [
        str(root / "backend/.venv/bin/python"),
        "-IB",
        "scripts/check_live_recovery.py",
        "--service",
        "collector",
    ]
    # 在当前主线检查真实录制状态，绝不把临时库配置传给门禁。
    clean = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PG", "FININTEL_", "M004_", "PYTHON"))
    }

    def idle() -> None:
        result = subprocess.run(gate, cwd=root, env=clean, stdout=subprocess.PIPE, timeout=10)
        if result.returncode:
            print(result.stdout.decode(), flush=True)
            raise RuntimeError("录制受保护或无法确认，停止本次测试")

    idle()
    local = (
        "/private/tmp"
        if sys.platform == "darwin" and sys.argv[1] == "--recording-closeout"
        else None
    )
    with TemporaryDirectory(prefix="finintel-long-", dir=local) as temp:
        if shutil.disk_usage(temp).free < 18 * 1024**3:
            raise RuntimeError("临时卷空间不足")
        args = [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-q",
            "-s",
            "--tb=short",
            "-m",
            "integration",
            "--basetemp",
            str(Path(temp) / "cases"),
            *(f"tests/integration/{case}" for case in suite),
        ]
        with subprocess.Popen(
            args, start_new_session=True, env={**os.environ, "TMPDIR": temp, "M004_LONG_ROOT": temp}
        ) as job:
            try:
                while True:
                    try:
                        return job.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        idle()
            finally:
                if job.poll() is None:
                    # 只终止自己创建的合成媒体测试，临时 PG 由外层脚本正常收尾。
                    os.killpg(job.pid, signal.SIGTERM)
                    try:
                        job.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(job.pid, signal.SIGKILL)


if __name__ == "__main__":
    sys.exit(main())
