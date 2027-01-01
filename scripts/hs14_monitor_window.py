"""HS-14 监控发布的前台协调窗口。无远程命令、业务访问或部署回执写入。"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import select
import sqlite3
import stat
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import coord
import coord_ci as ci
import coord_delivery as delivery
import coord_p3 as p3
import hs_resources
from coord_delivery import Blocked

TASK = "HS-14-MONITOR-RELEASE"
TARGETS = {"hs-prod/hs09-beszel": "beszel", "hs-prod/hs09-dozzle": "dozzle"}
WINDOW = 1800
ROLLBACK = 600


def require(ok: object, message: str) -> None:
    if not ok:
        raise Blocked(message)


def private_dir(path: Path) -> None:
    info = path.lstat()
    require(
        path.resolve() == path
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "窗口目录不受信",
    )


def read_plan(path: Path, pin: str) -> dict:
    """只读经独立核准的摘要清单。原件在各自执行端复核。"""
    private_dir(path.parent)
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as f:
        ci.check_file(path, f.fileno())
        data = f.read(4097)
    require(hashlib.sha256(data).hexdigest() == pin, "清单版本变化")
    plan = p3.decode(data, 4096)
    require(
        plan.keys() == {"target", "revision", "baseline", "materials", "deadline"},
        "清单字段",
    )
    require(plan["target"] in TARGETS, "监控目标不符")
    require(re.fullmatch(p3.COMMIT, plan["revision"]), "主线版本无效")
    base = plan["baseline"]
    require(re.fullmatch(r"[A-Za-z0-9._+-]{1,160}", base), "基线无效")
    require(type(plan["deadline"]) is int, "截止时间无效")
    materials = plan["materials"]
    require(type(materials) is dict and materials, "缺少材料")
    for key, value in materials.items():
        require(
            re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", key) and re.fullmatch(p3.SHA, value),
            "材料摘要无效",
        )
    for token in base.split("-"):
        if token.startswith(("src", "next")):
            pair = re.fullmatch(r"(src|next)([0-9a-f]{12,64})", token)
            require(
                pair and materials.get(pair[1], "").startswith(pair[2]),
                "基线与材料不匹配",
            )
    return plan


def check_context(
    repo: coord.Registry, plan: dict, opening: bool
) -> tuple[int, int | None]:
    rev, target, base = plan["revision"], plan["target"], plan["baseline"]
    require(ci.enabled(repo) and repo.root != repo.main, "仅限 home-dev 登记树")
    require(
        Path(__file__).resolve() == repo.main / "scripts/hs14_monitor_window.py",
        "须用主工程入口",
    )
    require(
        delivery.git(repo.main, "branch", "--show-current") == "master"
        and delivery.git(repo.main, "rev-parse", "HEAD") == rev,
        "主线已变化",
    )
    require(
        delivery.git(repo.main, "status", "--porcelain", "--untracked-files=no") == "",
        "主线有在途修改",
    )
    require(ci.last_ci() == (rev, True), "缺同版完整 CI")
    with repo.connect("ro") as db:
        db.execute("BEGIN")
        row = db.execute(
            "SELECT * FROM tasks WHERE task=? AND tree=? AND owner=?",
            (TASK, str(repo.root), coord.owner()),
        ).fetchone()
        require(
            row
            and row["branch"] == coord.git("branch", "--show-current")
            and p3.enabled(db),
            "非本批协调任务或原负责人",
        )
        delivery.guard(db, row)
        p3.check_claim(repo, db, coord.owner(), TASK, json.loads(row["paths"]))
        item = delivery.latest(db, row["branch"])
        require(
            item
            and item["state"] == "merged"
            and item["merged"] == rev
            and item["path"] == row["tree"]
            and item["task"] == TASK
            and item["head"] == delivery.clean(repo.root)
            and not item["released_by"]
            and not item["recycled"],
            "交付版本或登记树变化",
        )
        number = item["id"]
        require(
            not db.execute(
                "SELECT 1 FROM deployments WHERE delivery=? AND target=? AND state='deployed'",
                (number, target),
            ).fetchone(),
            "该目标已部署",
        )
        pending = db.execute(
            "SELECT * FROM deployments WHERE state='pending'"
        ).fetchall()
        if not opening:
            require(not pending, "有未核销窗口")
            return number, None
        require(
            os.environ.get("FININTEL_COORD_RUN") == "1"
            and tuple(
                os.environ.get("COORD_" + k) for k in ("REVISION", "TARGET", "BASELINE")
            )
            == (rev, target, base),
            "P2 入口参数不匹配",
        )
        require(
            len(pending) == 1
            and tuple(pending[0][k] for k in ("delivery", "target", "baseline"))
            == (number, target, base),
            "未匹配唯一在途尝试",
        )
        job = db.execute(
            "SELECT ticket FROM jobs WHERE task=? AND resource='deploy' AND pool='deploy' AND running=1",
            (TASK,),
        ).fetchone()
        require(job, "缺发布票")
        ticket = (repo.directory / str(job[0])).lstat()
        # P2 前台进程继承同一个持锁描述符。只读核验，不尝试补锁。
        require(
            any(
                fd.exists()
                and os.path.samestat(fd.stat(), ticket)
                and locked(int(fd.name))
                for fd in Path("/proc/self/fd").iterdir()
            ),
            "未继承 P2 发布锁",
        )
        return number, pending[0]["id"]


def locked(fd: int) -> bool:
    return any(
        line.startswith("lock:") and "FLOCK" in line and "WRITE" in line
        for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines()
    )


@contextmanager
def fixed_fd(fd: int, slot: int) -> Iterator[None]:
    if fd == slot:
        yield
        return
    require(not Path(f"/proc/self/fd/{slot}").is_symlink(), "预留描述符已被占用")
    os.dup2(fd, slot, inheritable=False)
    try:
        yield
    finally:
        os.close(slot)


@contextmanager
def exclusive(path: Path, slot: int, *, create: bool = False) -> Iterator[None]:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(
        os.open(path, flags | (os.O_CREAT if create else 0), 0o600), "rb"
    ) as stream:
        fd = stream.fileno()
        ci.check_file(path, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ci.check_file(path, fd)
        with fixed_fd(fd, slot):
            yield


@contextmanager
def locks(repo: coord.Registry, name: str) -> Iterator[Path]:
    root = Path.home() / ".local/share/hs-ci"
    folder = root / (name + "14")
    service = root.parent / ("hs-" + name)
    private_dir(root)
    private_dir(service)
    folder.mkdir(mode=0o700, exist_ok=True)
    private_dir(folder)
    with ExitStack() as stack:
        stack.enter_context(exclusive(folder / "guard", 9, create=True))
        (worker,) = stack.enter_context(ci.worker_lock(repo, True, time.monotonic()))
        stack.enter_context(fixed_fd(worker, 8))
        stack.enter_context(exclusive(service / "deploy.lock", 7))
        for slot, path in (
            (9, folder / "guard"),
            (8, root / "worker.lock"),
            (7, service / "deploy.lock"),
        ):
            ci.check_file(path, slot)
            require(locked(slot), "未持有全部监控锁")
        yield folder


def window_time(deadline: int) -> int:
    end = int(time.time()) + WINDOW
    require(end <= deadline, "不足完整窗口")
    return end


def write_control(path: Path, line: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        ci.check_file(path, fd)
        f.truncate(0)
        f.write(line + "\n")


@contextmanager
def marker(folder: Path, plan: dict, until: int) -> Iterator[None]:
    held = folder / "held"
    require(not os.path.lexists(held), "上次窗口标记待核对")
    line = " ".join(plan[k] for k in ("revision", "target", "baseline"))
    write_control(folder / "pid", str(os.getpid()))
    write_control(folder / "until", str(until))
    fd = os.open(held, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        try:
            ci.check_file(held, fd)
            f.write(line + "\n")
            f.flush()
            yield
        finally:
            ci.check_file(held, fd)
            held.unlink()


def wait_for_close(until: int, attempt: int) -> None:
    # 不延长窗口。只接受执行方在本前台输入的本次结束指令。
    stop = time.monotonic() + WINDOW
    recovery = False
    while (left := min(until - time.time(), stop - time.monotonic())) > 0:
        if not recovery and left <= ROLLBACK:
            print("仅回退", attempt, flush=True)
            recovery = True
        wait = left if recovery else left - ROLLBACK
        if select.select([sys.stdin], [], [], wait)[0]:
            line = sys.stdin.readline()
            require(line, "前台输入已关闭，保留待核销")
            if line.strip() == f"close {attempt}":
                return
    print("窗口到期，须核对实际结果", flush=True)


def run(path: Path, pin: str, opening: bool) -> None:
    repo = coord.Registry()
    plan = read_plan(path, pin)
    window_time(plan["deadline"])
    number, attempt = check_context(repo, plan, opening)
    if not opening:
        print("静态核对通过，未持锁", number, plan["target"], pin)
        return
    require(attempt is not None and sys.stdin.isatty(), "须保留原交互前台")
    with locks(repo, TARGETS[plan["target"]]) as folder:
        require(
            read_plan(path, pin) == plan
            and check_context(repo, plan, True) == (number, attempt),
            "锁内复核不一致",
        )
        until = window_time(plan["deadline"])
        require(not hs_resources.reason("heavy"), "HS-13 未放行")
        with marker(folder, plan, until):
            print(
                "窗口已持锁",
                number,
                attempt,
                pin,
                "截止",
                until,
                "仅回退起点",
                until - ROLLBACK,
                flush=True,
            )
            wait_for_close(until, attempt)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true")
    action.add_argument("--hold", action="store_true")
    args = parser.parse_args()
    try:
        run(args.manifest, args.sha256, args.hold)
    except Blocked as exc:
        sys.exit(f"停止开窗：{exc}")
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ):
        sys.exit("窗口或核验材料异常，保留现场")
