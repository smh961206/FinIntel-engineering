"""离线五进程容量长测。仅模拟可用字节，目录、文件锁与进程均为真实本机资源。"""

import argparse
import fcntl
import multiprocessing as mp
import os
import shutil
import time
from multiprocessing.synchronize import Barrier
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from finintel.recording.capacity import _pool, _reserve
from finintel.recording.rolling import RollingPolicy, StoragePressure

LANES = 5


def worker(base: Path, lane: int, barrier: Barrier, rounds: int) -> None:
    os.environ["FININTEL_MEDIA_DIR"] = str(base)
    root = base / str(lane)
    root.mkdir()
    policy = RollingPolicy(reserve_bytes=100)
    disk = SimpleNamespace(free=180)
    patch.object(shutil, "disk_usage", new=lambda _: disk).start()
    for step in range(rounds):
        # 在恰好可容两路和少一字节之间交替。
        disk.free = 180 - step % 2
        barrier.wait()
        try:
            handle = _reserve(root, policy, 10)
        except StoragePressure as exc:
            if "录制空间不足" not in str(exc):
                raise
            handle = None
        try:
            barrier.wait()
            if lane == 0:
                pool = _pool(root)
                slots = list(pool.iterdir())
                if len(slots) > 3:
                    raise RuntimeError("预留槽持续增长")
                active = 0
                for slot in slots:
                    with slot.open("rb") as stream:
                        try:
                            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            active += 1
                if active != 2 - step % 2:
                    raise RuntimeError(f"第 {step + 1} 轮准入数量异常 {active}")
            barrier.wait()
        finally:
            if handle is not None:
                handle.close()


def run(rounds: int) -> None:
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(LANES, timeout=20)
    start = time.monotonic()
    with TemporaryDirectory() as folder:
        children = [
            ctx.Process(target=worker, args=(Path(folder), i, barrier, rounds))
            for i in range(LANES)
        ]
        for child in children:
            child.start()
        try:
            for child in children:
                child.join()
                if child.exitcode != 0:
                    raise RuntimeError("容量长测失败")
        finally:
            for child in children:
                if child.is_alive():
                    child.terminate()
                child.join()
    print(
        "通过轮数", rounds, "申请次数", rounds * LANES, "耗时秒", round(time.monotonic() - start, 2)
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=1000)
    args = parser.parse_args()
    if args.rounds <= 0:
        parser.error("轮数必须为正数")
    run(args.rounds)
