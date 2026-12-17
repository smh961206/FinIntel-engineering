"""M0-F05 限容媒体演练。仅供 scripts/test_m0_f05.sh 使用。"""

import errno
import json
import os
import shutil
import subprocess
import tempfile
import wave
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .commands import decode_check_command, spool_video_command, video_command
from .disk_policy import GIB, Pressure, Reference, pressure, releasable, spool_admitted
from .spool_audio import SpoolAudioWorker, sha256_file

ROOT = Path("/drill")
MIB = 1024**2
SOURCE = ROOT / "source.ts"


def record(run: str, *, spool_enabled: bool = True) -> list[Path]:
    base = ROOT / "fixture" / run
    video, spool = base / "video", base / "spool"
    video.mkdir(parents=True)
    spool.mkdir()
    command = (
        spool_video_command(str(SOURCE), video, base / "progress", spool, 6)
        if spool_enabled
        else video_command(str(SOURCE), video, base / "progress")
    )
    # 使用已封闭的本地合成源，移除仅适用于 HTTP 的输入选项。
    del command[command.index("-rw_timeout") : command.index("-i")]
    subprocess.run(command, check=True, timeout=30)
    parts = sorted(spool.glob("*.ts"))
    assert len(parts) == (5 if spool_enabled else 0)
    assert len(list(video.glob("*.mkv"))) == 1
    return parts


def drain() -> None:
    # 在两轮录制之后才启动消费者，模拟音频端积压。
    worker = SpoolAudioWorker(ROOT, "fixture", ROOT / "audio", ROOT / "state.json")
    worker.start()
    worker.stop()


def verified_tasks(count: int) -> list[Path]:
    tasks = sorted((ROOT / "audio").glob("task-*.json"))
    assert len(tasks) == count
    runs: set[str] = set()
    for task in tasks:
        item = json.loads(task.read_text())
        runs.add(item["run_name"])
        assert item["intermediate_segment_count"] == 5
        assert 29 < item["duration_s"] < 31
        assert item["provider_called"] is False
        assert sha256_file(Path(item["path"])) == item["sha256"]
    assert runs == {f"run-{index:02d}" for index in range(1, count + 1)}
    return tasks


def verify_sealed(sealed: dict[Path, str]) -> None:
    for path, digest in sealed.items():
        if sha256_file(path) != digest:
            raise RuntimeError(f"已封存媒体被修改 {path.name}")
        if path.suffix in {".ts", ".mkv", ".wav"}:
            command = decode_check_command(path)
            command.insert(1, "-xerror")
            subprocess.run(command, check=True, timeout=20)


def simulate_full(sealed: dict[Path, str]) -> None:
    # 仅调整本次创建的无名文件，释放空间无需删除任何封存媒体。
    with tempfile.TemporaryFile(dir=ROOT, buffering=0) as filler:

        def fill_to(remaining: int) -> None:
            to_write = shutil.disk_usage(ROOT).free - remaining
            if not 0 < to_write <= 32 * MIB:
                raise ValueError("超出演练写入边界")
            while to_write:
                chunk = bytes(min(MIB, to_write))
                if filler.write(chunk) != len(chunk):
                    raise OSError("填充文件短写")
                to_write -= len(chunk)

        total, _, free = shutil.disk_usage(ROOT)
        assert free > total // 4
        previous = Pressure.NORMAL
        for percent, expected in [
            (81, Pressure.WARN),
            (91, Pressure.PAUSE_NEW),
            (96, Pressure.STOP_ACTIVE),
        ]:
            target = total * (100 - percent) // 100
            fill_to(target)
            # 按比例映射到 256 GiB，避免测试盘始终小于 2 GiB。
            previous = pressure(
                256 * GIB, shutil.disk_usage(ROOT).free * 256 * GIB // total, previous
            )
            assert previous == expected
        fill_to(65536)
        # 故意跳过预警，模拟另一写入者抢走空间。故障文件从未进入录制清单。
        partial = ROOT / "fault.partial.mkv"
        failed = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-xerror",
                "-i",
                str(SOURCE),
                "-c",
                "copy",
                str(partial),
            ],
            capture_output=True,
            timeout=20,
            check=False,
        )
        assert failed.returncode != 0
        assert b"No space left on device" in failed.stderr
        assert 0 < partial.stat().st_size < SOURCE.stat().st_size
        try:
            # FFmpeg 关闭输出后可能仍有少量可用页。逐页追加，最多探测原预留区加一页。
            filler.seek(4096, os.SEEK_END)
            for _ in range(65536 // 4096 + 1):
                assert os.write(filler.fileno(), b"x" * 4096) == 4096
        except OSError as exc:
            if exc.errno != errno.ENOSPC:
                raise
        else:
            raise RuntimeError("未实际触发 ENOSPC")
        assert shutil.disk_usage(ROOT).free == 0
        verify_sealed(sealed)
        print(
            f"告警、暂停新增、停止活动写入阈值命中。FFmpeg 退出 {failed.returncode}，"
            f"ENOSPC，未封存残片 {partial.stat().st_size} 字节"
        )
    assert (
        pressure(256 * GIB, shutil.disk_usage(ROOT).free * 256 * GIB // total, previous)
        < Pressure.PAUSE_NEW
    )


def main() -> None:
    if not __debug__ or Path.cwd() != ROOT or not ROOT.is_mount() or any(ROOT.iterdir()):
        raise SystemExit("仅允许空的独立演练挂载点")
    if shutil.disk_usage(ROOT).total != 32 * MIB or not any(
        row.split()[1:3] == [str(ROOT), "tmpfs"]
        for row in Path("/proc/mounts").read_text().splitlines()
    ):
        raise SystemExit("要求 32 MiB tmpfs")
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=10",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440",
            "-t",
            "30",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-g",
            "60",
            "-sc_threshold",
            "0",
            "-c:a",
            "aac",
            "-f",
            "mpegts",
            str(SOURCE),
        ],
        check=True,
        timeout=30,
    )
    first = record("run-01")
    first_bytes = sum(p.stat().st_size for p in first)
    second = record("run-02")
    pending = first_bytes + sum(p.stat().st_size for p in second)
    # 相同合成源每批大小已知。仅在运行边界决定是否接纳下一批。
    capacity = 2 * first_bytes
    assert pending == capacity
    admitted = spool_admitted(pending, first_bytes, 60, capacity=capacity, max_age_s=90)
    assert not admitted
    record("run-video-only", spool_enabled=admitted)
    fallback = next(ROOT.glob("fixture/run-video-only/video/*.mkv"))
    # 从保留的 MKV 补提音频，绝不将未排队的区间宣称为已转写。
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-i",
            str(fallback),
            "-vn",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(ROOT / "fallback.wav"),
        ],
        check=True,
        timeout=20,
    )
    with wave.open(str(ROOT / "fallback.wav"), "rb") as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, 16000)
        assert 29 * 16000 < audio.getnframes() < 31 * 16000
    drain()
    tasks = verified_tasks(2)
    now = datetime.now(UTC)
    due = now - timedelta(days=1)
    for reason in ("waiting_budget", "pending_asr"):
        assert not releasable((Reference("audio", due, frozenset({reason})),), now)
    sealed = {
        p: sha256_file(p) for p in ROOT.rglob("*") if p.suffix in {".wav", ".ts", ".mkv", ".json"}
    }
    print(
        f"积压 10 个 TS，共 {pending} 字节，达到演练上限后保留 MKV 并补提音频。"
        f"生成 {len(tasks)} 个待处理 WAV"
    )
    simulate_full(sealed)
    # 只有任务和 WAV 校验通过才将其对应的中间 TS 视为已消费。
    consumed = {
        Path(path) for task in tasks for path in json.loads(task.read_text())["source_paths"]
    }
    assert consumed == set(first + second)
    assert spool_admitted(0, first_bytes, 0, capacity=capacity, max_age_s=90)
    record("run-03")
    drain()
    verified_tasks(3)
    verify_sealed(sealed)
    recovered = [*ROOT.glob("fixture/run-03/video/*.mkv"), *ROOT.glob("audio/*run-03*.wav")]
    assert len(recovered) == 2
    verify_sealed({p: sha256_file(p) for p in recovered})
    print("已封存文件哈希和解码通过，新运行目录恢复录制及音频处理，无重复任务")


if __name__ == "__main__":
    main()
