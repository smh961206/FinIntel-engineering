"""COORD-P1/P2 同一台主机、同一 Git 仓库的开发任务和前台命令协调。"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

import coord_ci as ci
import coord_delivery as delivery
import coord_fake as fake
import coord_observe as observe
import coord_p3 as p3
from coord_delivery import Blocked

# 名称不同的重负载也共用一个名额。集成、发布仅提供互斥，不授予操作权限。
POOLS = {
    "unit": ("unit", 2),
    "merge": ("merge", 1),
    "deploy": ("deploy", 1),
    **{
        name: ("heavy", 1)
        for name in (
            "backend-test",
            "web-test",
            "browser",
            "build",
            "docker",
            "postgres",
            "media",
            "heavy",
            "ai",
            "gpu",
        )
    },
}
SCHEMA = """
CREATE TABLE tasks(
    task TEXT PRIMARY KEY, owner TEXT NOT NULL, generation TEXT NOT NULL,
    goal TEXT NOT NULL, issue TEXT NOT NULL, paths TEXT NOT NULL,
    tree TEXT UNIQUE NOT NULL, branch TEXT UNIQUE NOT NULL, base TEXT NOT NULL,
    updated INTEGER NOT NULL
);
CREATE TABLE jobs(
    ticket INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT UNIQUE REFERENCES tasks(task),
    resource TEXT NOT NULL, pool TEXT NOT NULL, running INTEGER NOT NULL DEFAULT 0
);
PRAGMA user_version=1;
"""


def git(*args: str) -> str:
    return subprocess.check_output(["git", "--no-optional-locks", *args], text=True).rstrip("\n")


def owner() -> str:
    value = os.environ.get("CODEX_THREAD_ID") or os.environ.get("COORD_OWNER")
    if not value or not re.fullmatch(r"[\w.-]{1,128}", value):
        raise Blocked("缺少有效对话标识，非 Codex 环境须设置唯一 COORD_OWNER")
    return value


def key(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold()


def scope(root: Path, path: str) -> str:
    p = Path(path)
    if (
        not p.parts
        or p.is_absolute()
        or ".." in p.parts
        or any(c in path for c in "*?[]")
        or key(p.parts[0]) in {".git", ".finintel-coord"}
        or (root / p).resolve() != root / p
    ):
        raise Blocked(f"请使用仓库内无通配符、无符号链接的相对路径 {path!r}")
    return key(p.as_posix())


def covers(parent: str, child: str) -> bool:
    return child == parent or child.startswith(parent + "/")


def conflicts(
    db: sqlite3.Connection,
    task: str,
    goal: str,
    issue: str,
    paths: list[str],
    *,
    extending: bool = False,
) -> None:
    def compact(s: str) -> str:
        return re.sub(r"[\W_]", "", key(s))

    if (
        not re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,79}", task)
        or ".." in task
        or task.endswith((".", ".LOCK"))
        or not compact(goal)
    ):
        raise Blocked("使用任务编号和明确的交付目标")
    for row in db.execute("SELECT * FROM tasks"):
        if extending and row["task"] == task:
            continue
        why = []
        if row["task"] == task:
            why.append("编号")
        if compact(row["goal"]) == compact(goal) or (issue and key(row["issue"]) == key(issue)):
            why.append("目标或根因")
        for held in json.loads(row["paths"]):
            if any(covers(held, p) or covers(p, held) for p in paths):
                why.append(held)
        if why:
            raise Blocked(f"冲突 {row['task']} · {row['goal']} · {', '.join(why)}，先协调原任务")


class Registry:
    def __init__(self) -> None:
        self.root = Path(git("rev-parse", "--show-toplevel")).resolve()
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
        if common.name != ".git" or self.root != Path.cwd():
            raise Blocked("须在普通仓库或其工作树根目录运行")
        self.main = common.parent
        if observe.retired(self.main):
            raise Blocked(observe.RETIRED)
        self.approved_merge: tuple[str, str, str, str, str, int] | None = None
        self.directory = self.main / ".finintel-coord"
        self.file = self.directory / "state.sqlite3"

    def primary(self) -> None:
        if self.root != self.main or git("branch", "--show-current") != "master":
            raise Blocked("请从已确认的 master 主工作区操作")

    def init(self) -> None:
        self.primary()
        self.directory.mkdir(mode=0o700)
        with self.connect("rwc") as db:
            db.executescript(SCHEMA)
            delivery.setup(db)
        print("已初始化", self.directory)

    @contextmanager
    def connect(self, mode: str = "rw") -> Iterator[sqlite3.Connection]:
        if self.directory.is_symlink() or self.file.is_symlink():
            raise Blocked("拒绝符号链接状态目录或数据库")
        db = sqlite3.connect(self.file.as_uri() + "?mode=" + mode, uri=True, timeout=4)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if mode == "rw" and db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise Blocked("调度库版本异常，保留现场")
            yield db
        finally:
            db.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            # 独占探测成功才可回收。未提交的删除不能先移除文件。
            dead = []
            for (ticket,) in db.execute("SELECT ticket FROM jobs").fetchall():
                lock = self.directory / str(ticket)
                with lock.open("rb") as stream:
                    try:
                        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        continue
                    db.execute("DELETE FROM jobs WHERE ticket=?", (ticket,))
                    dead.append(lock)
            delivery.setup(db)
            yield db
        for lock in dead:
            lock.unlink(missing_ok=True)

    def claim(self, args: argparse.Namespace) -> None:
        self.primary()
        paths = sorted({scope(self.main, p) for p in args.write})
        observe.warn(self.main, paths)
        base = git("rev-parse", "HEAD")
        with self.transaction() as db:
            if args.action == "start":
                existing = db.execute("SELECT * FROM tasks WHERE task=?", (args.task,)).fetchone()
                if (
                    existing
                    and existing["owner"] == owner()
                    and existing["goal"] == args.goal
                    and existing["issue"] == args.issue
                    and json.loads(existing["paths"]) == paths
                ):
                    delivery.guard(db, existing)
                    tree_path = Path(existing["tree"])
                    if (
                        not (tree_path / ".git").is_file()
                        or delivery.git(tree_path, "branch", "--show-current") != existing["branch"]
                    ):
                        raise Blocked("已认领目录或分支异常，先核对现场")
                    print("沿用现有认领", args.task, existing["branch"], existing["tree"])
                    return
            if args.action != "check":
                p3.check_claim(self, db, owner(), args.task, paths, opening=True)
            conflicts(db, args.task, args.goal, args.issue, paths)
            if args.action == "check":
                print("已登记任务中未发现冲突，尚未认领")
                return
            who = owner()
            gen = secrets.token_hex(8)
            prefix = "task" if ci.enabled(self) else "codex"
            branch = f"{prefix}/{args.task.lower()}-{gen}"
            # WSL 临时目录可能在关机后清空。交接后任务树与主仓库同盘持久化。
            parent = None
            if (self.directory / "primary-home-dev").is_file():
                parent = self.directory / "worktrees"
                parent.mkdir(mode=0o700, exist_ok=True)
                if parent.is_symlink() or parent.resolve() != parent:
                    raise Blocked("任务树父目录异常，保留现场")
            tree = Path(tempfile.mkdtemp(prefix="fi-coord-", dir=parent)).resolve() / "work"
            db.execute(
                "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    args.task,
                    who,
                    gen,
                    args.goal,
                    args.issue,
                    json.dumps(paths),
                    str(tree),
                    branch,
                    base,
                    int(time.time()),
                ),
            )
        # Git 失败也保留认领和潜在文件。禁止自动清理或重复建树。
        print(f"{args.task} {branch} {tree} 代次 {gen}", flush=True)
        git("worktree", "add", *ci.protected(branch), "-b", branch, str(tree), base)

    def attach(self, args: argparse.Namespace) -> None:
        """原执行者仅登记当前已存在的独立 Git 工作树，不创建或切换目录。"""
        who = owner()
        branch = git("branch", "--show-current")
        if (
            not branch
            or branch != args.branch
            or branch == "master"
            or self.root == self.main
            or self.main / "data" in self.root.parents
            or not (self.root / ".git").is_file()
            or (self.root / ".git").is_symlink()
        ):
            raise Blocked("仅原负责人可从已核对的独立分支工作树接入")
        paths = sorted({scope(self.root, p) for p in args.write})
        observe.warn(self.main, paths, exclude=self.root)
        base = (
            git("merge-base", "--all", "refs/heads/master", args.confirm_head)
            if (args.confirm_head == git("rev-parse", "HEAD"))
            else ""
        )
        if not base or len(base.splitlines()) != 1:
            raise Blocked("提交已变化或共同基线不唯一，请核对完整 HEAD")
        self.check_existing(branch, args.confirm_head)
        with self.transaction() as db:
            exists = db.execute(
                "SELECT * FROM tasks WHERE branch=? OR tree=?", (branch, str(self.root))
            ).fetchone()
            if exists:
                if (
                    exists["owner"] == who
                    and exists["task"] == args.task
                    and exists["tree"] == str(self.root)
                    and exists["branch"] == branch
                    and exists["goal"] == args.goal
                    and exists["issue"] == args.issue
                    and json.loads(exists["paths"]) == paths
                ):
                    delivery.guard(db, exists)
                    self.verify(exists)
                    print("已登记", args.task, branch)
                    return
                raise Blocked("分支或工作树已有负责人，不接管")
            if db.execute(
                "SELECT 1 FROM deliveries WHERE branch=? OR path=?",
                (branch, str(self.root)),
            ).fetchone():
                raise Blocked("已有交付记录，请沿用原流程")
            p3.check_claim(self, db, who, args.task, paths, opening=True)
            conflicts(db, args.task, args.goal, args.issue, paths)
            db.execute(
                "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    args.task,
                    who,
                    secrets.token_hex(8),
                    args.goal,
                    args.issue,
                    json.dumps(paths),
                    str(self.root),
                    branch,
                    base,
                    int(time.time()),
                ),
            )
            row = db.execute("SELECT * FROM tasks WHERE task=?", (args.task,)).fetchone()
            self.verify(row)
            self.check_existing(branch, args.confirm_head)
            delivery.event(db, row, who, "attach", args.confirm_head)
            db.execute("DELETE FROM contacts WHERE thread=?", (who,))
        print("已原地登记", args.task, branch, self.root)

    def check_existing(self, branch: str, head: str) -> None:
        info = git("worktree", "list", "--porcelain", "-z").split("\0\0")
        entry = next((e.split("\0") for e in info if e.startswith(f"worktree {self.root}\0")), [])
        if (
            f"HEAD {head}" not in entry
            or f"branch refs/heads/{branch}" not in entry
            or any(v.startswith(("locked", "prunable")) for v in entry)
            or git("ls-files", "--unmerged", "-z")
        ):
            raise Blocked("工作树已锁定、版本改变或有未解决冲突")
        meta = Path(git("rev-parse", "--absolute-git-dir"))
        if meta.parent != self.main / ".git/worktrees" or any(
            (meta / f).exists()
            for f in (
                "index.lock",
                "rebase-apply",
                "rebase-merge",
                "MERGE_HEAD",
                "CHERRY_PICK_HEAD",
                "REVERT_HEAD",
                "sequencer",
                "BISECT_START",
            )
        ):
            raise Blocked("Git 正在操作或工作树来源不明，保留现场")

    def contact(self, thread: str, state: str, receipt: str) -> None:
        self.primary()
        if not all(re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", s) for s in (thread, receipt)):
            raise Blocked("仅登记脱敏对话和回执编号")
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM tasks WHERE owner=?", (thread,)).fetchone():
                raise Blocked("已有登记，按任务事实展示")
            db.execute(
                "INSERT OR REPLACE INTO contacts VALUES(?,?,?,?)",
                (thread, state, receipt, int(time.time())),
            )
        print("已记录联系状态", thread[-8:], state)

    def resume(self, task: str) -> None:
        """仅补建因 Git 权限等原因未创建的工作树。"""
        self.primary()
        with self.transaction() as db:
            row = db.execute(
                "SELECT * FROM tasks WHERE task=? AND owner=?", (task, owner())
            ).fetchone()
            if not row or os.path.lexists(row["tree"]):
                raise Blocked("认领不匹配或已有工作现场，禁止覆盖")
            if db.execute(
                "SELECT 1 FROM events WHERE branch=? AND action='attach'",
                (row["branch"],),
            ).fetchone():
                raise Blocked("原地接入的目录不能通过补建恢复")
            branch = row["branch"]
            args = ["-b", branch, row["tree"], row["base"]]
            if git("branch", "--list", branch):
                if git("rev-parse", "refs/heads/" + branch) != row["base"]:
                    raise Blocked("已有分支改变，保留现场")
                args = [row["tree"], branch]
        git("worktree", "add", *ci.protected(branch), *args)

    def mine(self, db: sqlite3.Connection) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM tasks WHERE tree=? AND owner=?", (str(self.root), owner())
        ).fetchone()
        if not isinstance(row, sqlite3.Row) or git("branch", "--show-current") != row["branch"]:
            raise Blocked("当前对话、工作树或分支不匹配，请先查 status")
        delivery.guard(db, row)
        db.execute("UPDATE tasks SET updated=? WHERE task=?", (int(time.time()), row["task"]))
        return row

    def recover(self, db: sqlite3.Connection, args: argparse.Namespace) -> None:
        self.primary()
        self.idle(db, args.task)
        result = db.execute(
            "UPDATE tasks SET owner=?,generation=?,updated=? WHERE task=? AND generation=?",
            (owner(), secrets.token_hex(8), int(time.time()), args.task, args.confirm_stopped),
        )
        if not result.rowcount:
            raise Blocked("任务或代次已变化，重新核对")
        row = db.execute("SELECT * FROM tasks WHERE task=?", (args.task,)).fetchone()
        p3.check_claim(self, db, owner(), args.task, json.loads(row["paths"]))
        delivery.event(db, row, owner(), "recover", row["tree"])
        print("已接管原工作树，未改动文件。请查 status 和 history")

    @staticmethod
    def idle(db: sqlite3.Connection, task: str) -> None:
        if db.execute("SELECT 1 FROM jobs WHERE task=?", (task,)).fetchone():
            raise Blocked("命令仍在等待或运行，禁止变更归属")

    def verify(self, row: sqlite3.Row) -> None:
        paths = json.loads(row["paths"])
        changes = git("diff", "--name-only", "--no-renames", "-z", row["base"], "HEAD", "--")
        changes += git("diff", "--name-only", "--no-renames", "-z", row["base"], "--")
        changes += git("diff", "--cached", "--name-only", "--no-renames", "-z", row["base"], "--")
        changes += git("diff", "--name-only", "--no-renames", "-z", "--")
        changes += git("ls-files", "--others", "--exclude-standard", "-z")
        for name in filter(None, changes.split("\0")):
            if not any(covers(p, scope(self.root, name)) for p in paths):
                raise Blocked(f"超出认领范围 {name}，先协调并 extend")

    def manage(self, args: argparse.Namespace) -> None:
        if args.action == "extend":
            observe.warn(self.main, [scope(self.root, p) for p in args.write])
        with self.transaction() as db:
            if args.action == "status":
                for row in db.execute(
                    "SELECT tasks.*,ticket,resource,running FROM tasks "
                    "LEFT JOIN jobs USING(task) ORDER BY ticket, task"
                ):
                    item = dict(row)
                    item["paths"] = json.loads(item["paths"])
                    print(json.dumps(item, ensure_ascii=False))
                print("登记任务数", db.execute("SELECT count(*) FROM tasks").fetchone()[0])
                return
            if args.action == "recover":
                self.recover(db, args)
                return
            row = self.mine(db)
            task = row["task"]
            if args.action == "extend":
                paths = sorted(
                    set(json.loads(row["paths"])) | {scope(self.root, p) for p in args.write}
                )
                p3.check_claim(self, db, owner(), task, paths)
                conflicts(db, task, row["goal"], row["issue"], paths, extending=True)
                db.execute("UPDATE tasks SET paths=? WHERE task=?", (json.dumps(paths), task))
            elif args.action == "release":
                self.idle(db, task)
                self.verify(row)
                if git("status", "--porcelain", "--untracked-files=normal"):
                    raise Blocked("有未提交文件，保留认领和工作树")
                delivery.release(db, row, git("rev-parse", "HEAD"))
                db.execute("DELETE FROM contacts WHERE thread=?", (row["owner"],))
                db.execute("DELETE FROM tasks WHERE task=?", (task,))
            else:
                self.verify(row)
        print(task, args.action, "完成，保留工作树和分支")

    def integrate(self, args: argparse.Namespace) -> int:
        seconds = args.resume_seconds
        if not 0 <= seconds <= 900:
            raise Blocked("恢复窗口须为 0～900 秒")
        if not seconds or not ci.enabled(self):
            return self.run(args)
        deadline = time.monotonic() + seconds
        delay = 1
        while True:
            try:
                if not ci.enabled(self):
                    raise Blocked("主线角色已变化")
                args.wait = min(120, max(0, int(deadline - time.monotonic())))
                return self.run(args)
            except ci.Waiting as exc:
                reason = str(exc)
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", None) not in (
                    sqlite3.SQLITE_BUSY,
                    sqlite3.SQLITE_LOCKED,
                ):
                    raise
                reason = "登记库暂时忙"
            # run 已退出串行锁、SQLite 事务和任务票据，下轮重新验证归属与证据。
            if time.monotonic() + delay >= deadline:
                raise Blocked(f"合入恢复超时，保留队列。{reason}")
            print(reason, delay, "秒后复核", file=sys.stderr, flush=True)
            time.sleep(delay)
            if time.monotonic() >= deadline:
                raise Blocked("合入恢复超时，保留队列")
            delay = min(15, delay * 2)

    def run(self, args: argparse.Namespace) -> int:
        cmd = args.command
        if cmd and cmd[0] == "--":
            cmd = cmd[1:]
        if (
            (not cmd and args.action != "integrate")
            or not 0 <= args.wait <= 3600
            or os.environ.get("FININTEL_COORD_RUN")
        ):
            raise Blocked("请提供前台命令，等待限 0～3600 秒，禁止嵌套排队")
        pool, limit = POOLS[args.resource]
        with self.transaction() as db:
            row = self.mine(db)
            self.verify(row)
            self.idle(db, row["task"])
            cursor = db.execute(
                "INSERT INTO jobs(task,resource,pool) VALUES (?,?,?)",
                (row["task"], args.resource, pool),
            )
            ticket = cursor.lastrowid
            stream = (self.directory / str(ticket)).open("ab")
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with stream:
            deadline = time.monotonic() + args.wait
            print(f"申请 {args.resource} 队号 {ticket}", file=sys.stderr, flush=True)
            while True:
                with self.transaction() as db:
                    current = self.mine(db)
                    if (
                        current["generation"] != row["generation"]
                        or not db.execute(
                            "SELECT 1 FROM jobs WHERE task=? AND ticket=?",
                            (row["task"], ticket),
                        ).fetchone()
                    ):
                        raise Blocked("归属或排队记录变化")
                    ahead = db.execute(
                        "SELECT count(*) FROM jobs WHERE pool=? AND ticket<?",
                        (pool, ticket),
                    ).fetchone()[0]
                    if ahead < limit:
                        self.verify(current)
                        db.execute("UPDATE jobs SET running=1 WHERE ticket=?", (ticket,))
                        break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Blocked("资源忙，等待超时，未执行命令")
                time.sleep(min(remaining, 0.5))
            kind = args.resource if args.resource in ("ai", "gpu") else "heavy"
            with ci.worker_lock(self, pool == "heavy", deadline, kind) as extra:
                with self.transaction() as db:
                    current = self.mine(db)
                    if current["generation"] != row["generation"]:
                        raise Blocked("等待期间任务归属变化")
                    self.verify(current)
                if args.action in ("validate", "regress"):
                    return delivery.validate(self, row, args, cmd, stream.fileno(), extra)
                if args.action == "integrate":
                    if args.resume_seconds and ci.enabled(self):
                        with self.connect("ro") as db:
                            item = delivery.ticket(db, row)
                            if item["id"] != args.confirm or not item["evidence_id"]:
                                raise Blocked("请核对队首交付号并先执行 regress")
                            delivery.pin_merge(self, row, item)
                    with ci.serial(self):
                        return delivery.integrate(self, row, args.confirm, stream.fileno())
                if args.resource == "merge":
                    raise Blocked("主线合入请使用 submit、regress、integrate")
                env = {**os.environ, "FININTEL_COORD_RUN": "1"}
                if args.resource == "deploy":
                    delivery.reserve(self, row, args)
                    env.update(
                        COORD_REVISION=args.revision,
                        COORD_TARGET=args.target,
                        COORD_BASELINE=args.baseline,
                    )
                # 父进程意外退出时，继承描述符的前台子进程继续持锁。
                code = subprocess.run(
                    cmd,
                    check=False,
                    pass_fds=(stream.fileno(), *extra),
                    env=env,
                ).returncode
                return code if code >= 0 else 128 - code


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("init", "status", "verify", "release", "board"):
        sub.add_parser(name)
    for name in ("claim", "check", "extend", "start"):
        p = sub.add_parser(name)
        if name != "extend":
            if name == "start":
                p.add_argument("task", nargs="?", type=str.upper)
            else:
                p.add_argument("task", type=str.upper)
            p.add_argument("--goal", required=True)
            p.add_argument("--issue", default="")
        p.add_argument("--write", nargs="+", required=True)
    p = sub.add_parser("attach")
    p.add_argument("task", type=str.upper)
    p.add_argument("--confirm-head", required=True)
    p.add_argument("--branch", required=True)
    p.add_argument("--goal", required=True)
    p.add_argument("--issue", default="")
    p.add_argument("--write", nargs="+", required=True)
    p = sub.add_parser("contact")
    p.add_argument("thread")
    p.add_argument("--state", required=True, choices=("notified", "readonly", "conflict", "ended"))
    p.add_argument("--receipt", required=True)
    sub.add_parser("resume").add_argument("task", type=str.upper)
    p = sub.add_parser("recover")
    p.add_argument("task", type=str.upper)
    p.add_argument("--confirm-stopped", required=True, metavar="原代次")
    p = sub.add_parser("run")
    p.add_argument("--resource", choices=sorted(POOLS), required=True)
    p.add_argument("--wait", type=int, default=120)
    p.add_argument("--delivery", type=int)
    p.add_argument("--target", type=delivery.label)
    p.add_argument("--baseline", type=delivery.label)
    p.add_argument("command", nargs=argparse.REMAINDER)
    sub.add_parser("finish").add_argument("delivery", type=int)
    for label in ("test-pin", "test-unpin", "fake-stage"):
        sub.add_parser(label).add_argument("revision")
    p3.options(sub)
    delivery.options(sub)
    args = parser.parse_args(argv)
    try:
        repo = Registry()
        if args.action == "init":
            repo.init()
        elif args.action in ("test-pin", "test-unpin", "fake-stage"):
            fake.stage(repo, owner(), args.action, args.revision)
        elif args.action == "finish":
            with ci.serial(repo):
                ci.finish(repo, owner(), args.delivery, local_only=True)
        elif args.action == "p3":
            p3.run(repo, owner(), args)
        elif args.action == "board":
            print(observe.board(repo.main))
        elif args.action in ("check", "claim", "start"):
            if not args.task:
                args.task = (
                    "LOCAL-" + hashlib.sha256(key(args.goal).encode()).hexdigest()[:10].upper()
                )
            repo.claim(args)
        elif args.action == "attach":
            repo.attach(args)
        elif args.action == "contact":
            repo.contact(args.thread, args.state, args.receipt)
        elif args.action == "resume":
            repo.resume(args.task)
        elif args.action == "integrate":
            return repo.integrate(args)
        elif args.action in ("run", "validate", "regress"):
            return repo.run(args)
        elif args.action in ("status", "verify", "extend", "release", "recover"):
            repo.manage(args)
        else:
            delivery.manage(
                repo,
                args,
                "" if args.action in ("queue", "history", "evidence") else owner(),
            )
        return 0
    except (Blocked, sqlite3.Error, OSError, subprocess.CalledProcessError) as exc:
        print("协调停止，保留现场。", exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
