"""home-dev 协作。只使用与 CI 约定的状态和文件锁。"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import coord_delivery as delivery
import hs_resources
from coord_delivery import Blocked

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterator

    from coord import Registry

STEPS = frozenset(
    [
        "isolation",
        "uv",
        "pnpm",
        "ruff",
        "format",
        "mypy",
        "scripts",
        "backend",
        "web-lint",
        "web-format-check",
        "web-typecheck",
        "web-api-check",
        "web-test",
        "build",
        "contracts",
    ]
)


class Waiting(Blocked):
    """前序仍在收尾或同步锁正忙，释放本轮资源后可再核对。"""


def enabled(repo: Registry) -> bool:
    marker = repo.directory / "primary-home-dev"
    if marker.is_symlink():
        raise Blocked("主线标记异常")
    return marker.is_file()


def protected(branch: str) -> list[str]:
    return ["--lock", "--reason", f"coord:{branch}"] if branch.startswith("task/") else []


def check_file(path: Path, fd: int) -> None:
    meta = os.fstat(fd)
    if (
        path.resolve() != path
        or not stat.S_ISREG(meta.st_mode)
        or meta.st_nlink != 1
        or meta.st_uid != os.getuid()
        or stat.S_IMODE(meta.st_mode) != 0o600
        or not os.path.samestat(meta, path.lstat())
    ):
        raise Blocked("CI 文件归属、权限或位置异常")


@contextmanager
def worker_lock(
    repo: Registry, heavy: bool, deadline: float, kind: str = "heavy"
) -> Iterator[tuple[int, ...]]:
    if not heavy or not enabled(repo):
        if kind != "heavy":
            raise Blocked("AI 和 GPU 调度要求已接入的 home-dev")
        yield ()
        return
    path = Path.home() / ".local/share/hs-ci/worker.lock"
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        fd = stream.fileno()
        check_file(path, fd)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                message = "完整 CI 占用重任务锁"
            else:
                check_file(path, fd)
                reason = hs_resources.reason(kind, optional=True)
                if not reason:
                    # 由描述符的最后持有者释放，确保前台子进程可继承。
                    yield (fd,)
                    return
                fcntl.flock(fd, fcntl.LOCK_UN)
                if reason in {"invalid", "unavailable", "disabled", "kind"}:
                    raise Blocked(f"资源准入不可用 {reason}，未执行")
                message = f"资源准入等待 {reason}"
            left = deadline - time.monotonic()
            if left <= 0:
                raise Blocked(f"{message}，超时未执行")
            time.sleep(min(0.25, left))
            if time.monotonic() >= deadline:
                raise Blocked(f"{message}，超时未执行")


def last_ci() -> tuple[str, bool]:
    path = Path.home() / ".local/share/hs-ci/last.json"
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        check_file(path, src.fileno())
        try:
            result = json.load(src)
        except ValueError:
            raise Blocked("CI 结果无法解析") from None
    if not isinstance(result, dict) or not re.fullmatch(
        "[0-9a-f]{40}", str(result.get("commit", ""))
    ):
        raise Blocked("缺少有效的 CI 版本")
    steps = result.get("steps")
    passed = (
        result.get("state") == "PASS"
        and isinstance(steps, dict)
        and steps.keys() >= STEPS
        and all(type(value) is int and value == 0 for value in steps.values())
    )
    return result["commit"], passed


def require_published(repo: Registry, base: str) -> None:
    """在主线串行锁内核对前一个合入点，不能用清理或旧回执代替公开确认。"""
    with repo.connect("ro") as db:
        pending = db.execute(
            "SELECT delivery FROM deployments WHERE state='pending' ORDER BY id LIMIT 1"
        ).fetchone()
        if pending:
            raise Blocked(f"交付 {pending['delivery']} 发布尚未核销，等待原负责人核查")
        item = db.execute(
            "SELECT * FROM deliveries WHERE state='merged' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if item is None:
            return  # 首次交付
        if item["merged"] != base:
            raise Blocked("主线与最近合入记录不一致，先核对现场")
        number = item["id"]
        actor = item["released_by"]
        if not actor or not item["recycled"]:
            raise Waiting(f"交付 {number} 尚未收尾，等待原负责人核销")
        receipt = db.execute(
            "SELECT actor,action,detail FROM events WHERE branch=? AND action LIKE 'push-%' "
            "ORDER BY id DESC LIMIT 1",
            (item["branch"],),
        ).fetchone()
        if (
            receipt
            and receipt["actor"] == actor
            and receipt["action"] in ("push-pending", "push-deferred")
            and receipt["detail"] == item["base"] + " " + base
        ):
            raise Waiting(f"交付 {number} 缺少公开确认，等待原负责人同步")
        if (
            not receipt
            or receipt["actor"] != actor
            or receipt["action"] != "push-confirmed"
            or receipt["detail"] != item["base"] + " " + base
            or not db.execute(
                "SELECT 1 FROM events WHERE branch=? AND actor=? AND action='cleanup' AND detail=?",
                (item["branch"], actor, item["head"] + " " + base),
            ).fetchone()
        ):
            raise Blocked(f"交付 {number} 缺少清理或公开确认，请原负责人核对 history 后收尾")


def merge_gate(repo: Registry, row: sqlite3.Row, base: str) -> None:
    if not enabled(repo):
        return
    require_published(repo, base)
    revision, passed = last_ci()
    if not delivery.ancestor(repo.main, revision, base):
        raise Blocked("CI 结果不属于当前主线")
    if passed:
        return
    if not row["task"].startswith("CI-FIX-"):
        raise Blocked("完整 CI 未通过，暂停普通合入")
    # 只统计本次连续故障区间中已实际合入的修复。每次等待上次修复完整结果。
    if base != revision:
        raise Blocked("上一轮修复尚无结果")
    with repo.transaction() as db:
        recent = db.execute(
            "SELECT task FROM deliveries WHERE state='merged' ORDER BY id DESC LIMIT 3"
        ).fetchall()
        if len(recent) == 3 and all(item["task"].startswith("CI-FIX-") for item in recent):
            raise Blocked("已连续合入三次修复，需人工处理")


def initial(item: sqlite3.Row) -> bool:
    # 仅兼容创建自动化本身的这一项已审核交付，不扩大历史树范围。
    return bool(
        item["task"] == "HS-07-08-CI1" and item["branch"] == "codex/hs-07-08-ci1-3d2a9838db16e482"
    )


def finish(repo: Registry, actor: str, number: int, *, local_only: bool = False) -> None:
    """从主目录定向回收已释放任务，不从同 SHA 或目录名推断归属。"""
    repo.primary()
    with repo.transaction() as db:
        item = db.execute(
            "SELECT * FROM deliveries WHERE id=? AND state='merged'", (number,)
        ).fetchone()
        if (
            not item
            or item["released_by"] != actor
            or item["recycled"]
            or not (item["branch"].startswith("task/") or initial(item))
            or not enabled(repo)
        ):
            raise Blocked("仅限已释放的新任务，旧分支保留")
        branch = item["branch"]
        tree = Path(item["path"])
        if (
            tree.parent.parent != repo.directory / "worktrees"
            or tree.resolve() != tree
            or (
                not initial(item)
                and not re.fullmatch(
                    "task/" + re.escape(item["task"].lower()) + "-[a-f0-9]{16}", branch
                )
            )
            or db.execute(
                "SELECT 1 FROM tasks WHERE branch=? OR tree=?", (branch, str(tree))
            ).fetchone()
        ):
            raise Blocked("仍有登记或目录来源异常")
        if local_only:
            delivery.event(db, item, actor, "push-deferred", item["base"] + " " + item["merged"])
        try:
            check_tree(repo, item, tree)
            delivery.git(repo.main, "worktree", "unlock", str(tree))
            try:
                delivery.recycle(repo, db, item, actor, item["head"])
            finally:
                if tree.exists():
                    delivery.git(
                        repo.main,
                        "worktree",
                        "lock",
                        "--reason",
                        "coord:" + branch,
                        str(tree),
                    )
            if delivery.git(repo.main, "rev-parse", "refs/heads/" + branch) != item["head"]:
                raise Blocked("分支更新，保留分支")
            delivery.git(repo.main, "branch", "-d", "--", branch)
        except (Blocked, subprocess.SubprocessError, OSError) as e:
            reason = str(e) if isinstance(e, Blocked) else "Git 或文件检查失败"
            delivery.event(db, item, actor, "cleanup-deferred", reason)
        else:
            delivery.event(db, item, actor, "cleanup", item["head"] + " " + item["merged"])
            print("已回收本次工作树及本地分支", item["head"], item["merged"])
            return
    raise Blocked(reason)


def check_tree(repo: Registry, item: sqlite3.Row, tree: Path) -> None:
    git = delivery.git
    gd = Path(git(tree, "rev-parse", "--absolute-git-dir"))
    expected = (
        "HS-07-08-CI1 active 3d2a9838db16e482" if initial(item) else "coord:" + item["branch"]
    )
    if (
        (gd / "locked").read_text().strip() != expected
        or any(
            (gd / name).exists()
            for name in (
                "index.lock",
                "MERGE_HEAD",
                "rebase-merge",
                "rebase-apply",
                "CHERRY_PICK_HEAD",
                "REVERT_HEAD",
                "sequencer",
                "BISECT_START",
            )
        )
        or not delivery.ancestor(repo.main, item["head"], item["merged"])
        or not delivery.ancestor(repo.main, item["merged"], "master")
        or git(
            repo.main,
            "for-each-ref",
            "--format=%(upstream)",
            "refs/heads/" + item["branch"],
        )
        or git(repo.main, "branch", "-r", "--list", "*/" + item["branch"])
    ):
        raise Blocked("外部锁、在途 Git 操作、远端引用或版本漂移，需人工核实")
    for path in (tree, gd):
        probe = subprocess.run(
            ["lsof", "-t", "+D", str(path)], capture_output=True, timeout=5, check=False
        )
        if probe.returncode != 1 or probe.stdout or probe.stderr:
            raise Blocked("占用或占用状态不明")


@contextmanager
def serial(repo: Registry) -> Iterator[None]:
    """让合入和 GitHub 收尾共享同一把短期排他锁。"""
    if not enabled(repo):
        yield
        return
    fd = os.open(repo.directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise Waiting("主线正在合并或同步，请稍后重试") from error
        yield
    finally:
        os.close(fd)
