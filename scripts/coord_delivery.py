"""本机离线证据、集成队列、发布核对和任务交接。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from coord import Registry


class Blocked(Exception):
    """需要先处理冲突或恢复现场。"""


# 保留 P1 的表和版本，旧工作树仍能结束自己的作业。禁止 executescript 隐式提交。
TABLES = (
    """CREATE TABLE IF NOT EXISTS contacts(
    thread TEXT PRIMARY KEY, state TEXT NOT NULL, receipt TEXT NOT NULL,
    updated INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS evidence(
    id INTEGER PRIMARY KEY, task TEXT, tree_id TEXT, suite TEXT, fingerprint TEXT,
    tests INTEGER, result TEXT, created INTEGER)""",
    """CREATE TABLE IF NOT EXISTS deliveries(
    id INTEGER PRIMARY KEY, task TEXT, branch TEXT, path TEXT, head TEXT, state TEXT,
    base TEXT, tree_id TEXT, evidence_id INTEGER REFERENCES evidence(id),
    merged TEXT, released_by TEXT, recycled INTEGER DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY, task TEXT, branch TEXT, actor TEXT, action TEXT,
    detail TEXT, created INTEGER)""",
    """CREATE TABLE IF NOT EXISTS deployments(
    id INTEGER PRIMARY KEY, delivery INTEGER REFERENCES deliveries(id),
    target TEXT, baseline TEXT, state TEXT, proof TEXT)""",
)


def setup(db: sqlite3.Connection) -> None:
    for sql in TABLES:
        db.execute(sql)


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", root, *args], text=True).strip()


def event(db: sqlite3.Connection, row: sqlite3.Row, actor: str, action: str, detail: str) -> None:
    db.execute(
        "INSERT INTO events(task,branch,actor,action,detail,created) VALUES(?,?,?,?,?,?)",
        (row["task"], row["branch"], actor, action, detail, int(time.time())),
    )


def latest(db: sqlite3.Connection, branch: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = db.execute(
        "SELECT * FROM deliveries WHERE branch=? AND state!='withdrawn' ORDER BY id DESC LIMIT 1",
        (branch,),
    ).fetchone()
    return row


def guard(db: sqlite3.Connection, row: sqlite3.Row) -> None:
    last = db.execute(
        "SELECT action FROM events WHERE branch=? AND action IN ('handoff','recover') "
        "ORDER BY id DESC LIMIT 1",
        (row["branch"],),
    ).fetchone()
    if last and last[0] == "handoff":
        raise Blocked("已交接，须先确认原执行者停止并 recover")


def release(db: sqlite3.Connection, row: sqlite3.Row, head: str) -> None:
    item = latest(db, row["branch"])
    if item:
        if item["state"] != "merged" or head != item["head"]:
            raise Blocked("交付未合入或提交已改变，先核对队列")
        if db.execute(
            "SELECT 1 FROM deployments WHERE delivery=? AND state='pending'",
            (item["id"],),
        ).fetchone():
            raise Blocked("发布结果未核对")
        db.execute("UPDATE deliveries SET released_by=? WHERE id=?", (row["owner"], item["id"]))
    event(db, row, row["owner"], "release", head)


def listing(db: sqlite3.Connection, args: argparse.Namespace) -> None:
    tables = {"history": "events", "evidence": "evidence", "queue": "deliveries"}
    table = tables[args.action]
    query = f"SELECT * FROM {table}"
    for row in db.execute(query + " ORDER BY id"):
        if args.task and row["task"] != args.task:
            continue
        data = dict(row)
        if table == "deliveries":
            data["deployments"] = [
                dict(r)
                for r in db.execute("SELECT * FROM deployments WHERE delivery=?", (row["id"],))
            ]
        print(json.dumps(data, ensure_ascii=False))


def clean(root: Path) -> str:
    if git(root, "status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none"):
        raise Blocked("请先保存并提交候选改动")
    return git(root, "rev-parse", "HEAD")


def ticket(db: sqlite3.Connection, row: sqlite3.Row) -> sqlite3.Row:
    item = db.execute(
        "SELECT * FROM deliveries WHERE state='queued' ORDER BY id LIMIT 1"
    ).fetchone()
    if not isinstance(item, sqlite3.Row) or item["branch"] != row["branch"]:
        raise Blocked("仅队首可操作，请查 queue")
    if item["head"] != clean(Path(row["tree"])):
        raise Blocked("提交已变化，withdraw 后重新 submit")
    return item


def manage(repo: Registry, args: argparse.Namespace, actor: str) -> None:
    action = args.action
    with repo.transaction() as db:
        if action in ("queue", "evidence", "history"):
            listing(db, args)
            return
        if action in ("record", "recycle"):
            repo.primary()
            item = db.execute(
                "SELECT * FROM deliveries WHERE id=? AND state='merged'",
                (args.delivery,),
            ).fetchone()
            if not item:
                raise Blocked("没有对应的已合入版本")
            if action == "recycle":
                recycle(repo, db, item, actor, args.confirm)
            else:
                record(repo, db, item, actor, args)
            return
        row = repo.mine(db)
        repo.idle(db, row["task"])
        item = latest(db, row["branch"])
        if action == "handoff":
            detail = json.dumps(
                {
                    "done": args.done,
                    "next": args.next,
                    "blocker": args.blocker,
                    "head": git(repo.root, "rev-parse", "HEAD"),
                    "dirty": bool(git(repo.root, "status", "--porcelain")),
                },
                ensure_ascii=False,
            )
        elif action == "withdraw":
            if not item or item["state"] != "queued":
                raise Blocked("无待撤回项")
            base = git(repo.main, "rev-parse", "refs/heads/master")
            if ancestor(repo.main, item["head"], base):
                raise Blocked("已进入主线，先核对实际版本")
            db.execute("UPDATE deliveries SET state='withdrawn' WHERE id=?", (item["id"],))
            detail = str(item["id"])
        else:
            repo.verify(row)
            if item:
                raise Blocked("该分支已有交付，查 queue")
            head = clean(repo.root)
            from coord_p3 import check_submission

            check_submission(repo, db, row, head)
            if ancestor(repo.main, head, git(repo.main, "rev-parse", "refs/heads/master")):
                raise Blocked("已在主线，无需重复合入")
            cursor = db.execute(
                "INSERT INTO deliveries(task,branch,path,head,state) VALUES(?,?,?,?,'queued')",
                (row["task"], row["branch"], row["tree"], head),
            )
            detail = str(cursor.lastrowid)
        event(db, row, actor, action, detail)
    print(action, detail)


def ancestor(root: Path, head: str, base: str) -> bool:
    result = subprocess.run(
        ["git", "-C", root, "merge-base", "--is-ancestor", head, base], check=False
    )
    if result.returncode not in (0, 1):
        raise Blocked("无法判断提交关系")
    return result.returncode == 0


def recycle(
    repo: Registry,
    db: sqlite3.Connection,
    item: sqlite3.Row,
    actor: str,
    confirm: str | None,
) -> None:
    path = Path(item["path"])
    if (
        db.execute(
            "SELECT 1 FROM events WHERE branch=? AND action='attach'", (item["branch"],)
        ).fetchone()
        or actor != item["released_by"]
        or item["recycled"]
        or path == repo.main
        or path.name != "work"
        or not path.parent.name.startswith("fi-coord-")
        or path.resolve() != path
        or not (path / ".git").is_file()
        or db.execute(
            "SELECT 1 FROM tasks WHERE tree=? OR branch=?", (str(path), item["branch"])
        ).fetchone()
    ):
        raise Blocked("仅允许原负责人回收已解除认领的受管目录")
    if (
        Path(git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
        != repo.main / ".git"
        or git(path, "branch", "--show-current") != item["branch"]
        or git(path, "rev-parse", "HEAD") != item["head"]
        or not ancestor(repo.main, item["merged"], "HEAD")
        or git(
            path,
            "status",
            "--porcelain",
            "--ignored",
            "--untracked-files=all",
            "--ignore-submodules=none",
        )
        or git(path, "stash", "list")
        or any(x[:1] != "H" for x in git(path, "ls-files", "-v", "-z").split("\0") if x)
    ):
        raise Blocked("存在未保存、忽略、暂存现场或版本漂移，保留工作树")
    entry = next(
        (
            e
            for e in git(repo.main, "worktree", "list", "--porcelain", "-z").split("\0\0")
            if e.startswith(f"worktree {path}\0")
        ),
        "",
    )
    if not entry or "\0locked" in entry or "\0prunable" in entry:
        raise Blocked("工作树未登记或已锁定")
    if not confirm:
        print("仅预览", path, item["head"])
        return
    if confirm != item["head"]:
        raise Blocked("须提供预览中的完整提交")
    git(repo.main, "worktree", "remove", str(path))
    db.execute("UPDATE deliveries SET recycled=1 WHERE id=?", (item["id"],))
    event(db, item, actor, "recycle", str(path))
    print("已移除该工作树，保留分支")


def report_count(path: Path) -> int:
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 16_000_000:
        return 0
    try:
        xml = ET.parse(path).getroot()
    except ET.ParseError:
        return 0
    if xml.tag not in ("testsuite", "testsuites"):
        return 0
    for node in xml.iter():
        if node.tag in ("error", "failure", "skipped") or any(
            node.get(k, "0") != "0" for k in ("errors", "failures", "skipped", "disabled")
        ):
            return 0
    cases = list(xml.iter("testcase"))
    if any(
        t.get("status", "").lower() in ("disabled", "notrun", "skipped", "failed") for t in cases
    ):
        return 0
    for suite in xml.iter():
        if (
            suite.tag in ("testsuite", "testsuites")
            and "tests" in suite.attrib
            and suite.get("tests") != str(sum(1 for _ in suite.iter("testcase")))
        ):
            return 0
    return len(cases)


def snapshot(
    repo: Registry, tree: str, cmd: list[str], fd: int, extra: tuple[int, ...] = ()
) -> tuple[int, int]:
    with tempfile.TemporaryDirectory(prefix="coord-test-") as folder:
        temp = Path(folder)
        root = temp / "source"
        root.mkdir()
        env = {
            **os.environ,
            "GIT_DIR": str(repo.main / ".git"),
            "GIT_WORK_TREE": str(root),
            "GIT_INDEX_FILE": str(temp / "index"),
        }
        subprocess.run(["git", "read-tree", tree], env=env, cwd=root, check=True)
        subprocess.run(["git", "checkout-index", "--all"], env=env, cwd=root, check=True)
        report = temp / "results.xml"
        argv = [arg.replace("{junit}", str(report)) for arg in cmd]
        rc = subprocess.run(
            argv,
            cwd=root,
            pass_fds=(fd, *extra),
            check=False,
            env={**os.environ, "FININTEL_COORD_RUN": "1"},
        ).returncode
        if rc:
            return rc, 0
        if subprocess.run(
            ["git", "diff", "--quiet", tree, "--"], cwd=root, env=env, check=False
        ).returncode:
            return 2, 0
        count = report_count(report)
        return (0 if count else 2), count


def validate(
    repo: Registry,
    row: sqlite3.Row,
    args: argparse.Namespace,
    cmd: list[str],
    fd: int,
    extra: tuple[int, ...] = (),
) -> int:
    if not any("{junit}" in a for a in cmd):
        raise Blocked("需通过 {junit} 生成当次 JUnit XML，未执行")
    head = clean(repo.root)
    base = git(repo.main, "rev-parse", "refs/heads/master")
    tree = git(repo.root, "rev-parse", "HEAD^{tree}")
    regression = args.action == "regress"
    if regression:
        with repo.transaction() as db:
            item = ticket(db, row)
            db.execute("UPDATE deliveries SET evidence_id=NULL WHERE id=?", (item["id"],))
        tree = git(repo.root, "merge-tree", "--write-tree", base, head).splitlines()[0]
    identity = [
        tree,
        args.suite,
        args.environment,
        args.config,
        args.sample,
        cmd,
        platform.platform(),
        sys.version,
        sys.executable,
    ]
    fingerprint = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    with repo.transaction() as db:
        last = db.execute(
            "SELECT * FROM evidence WHERE fingerprint=? ORDER BY id DESC LIMIT 1",
            (fingerprint,),
        ).fetchone()
        if not regression and not args.fresh and last and last["result"] == "passed":
            if clean(repo.root) != head:
                raise Blocked("代码版本已变化")
            event(db, row, row["owner"], "reuse", str(last["id"]))
            print("精确复用离线证据", last["id"], last["tests"], tree)
            return 0
        eid = db.execute(
            "INSERT INTO evidence(task,tree_id,suite,fingerprint,result,created) "
            "VALUES(?,?,?,?,'pending',?)",
            (row["task"], tree, args.suite, fingerprint, int(time.time())),
        ).lastrowid
    rc, count = snapshot(repo, tree, cmd, fd, extra)
    if clean(repo.root) != head or (
        regression and git(repo.main, "rev-parse", "refs/heads/master") != base
    ):
        raise Blocked("等待或测试时版本发生变化，不登记通过")
    with repo.transaction() as db:
        if regression and not rc:
            item = ticket(db, row)
            db.execute(
                "UPDATE deliveries SET base=?,tree_id=?,evidence_id=? WHERE id=?",
                (base, tree, eid, item["id"]),
            )
        db.execute(
            "UPDATE evidence SET result=?,tests=? WHERE id=?",
            ("failed" if rc else "passed", count, eid),
        )
    print("离线证据", eid, tree, "通过项", count, "退出", rc)
    return rc if rc >= 0 else 128 - rc


def pin_merge(repo: Registry, row: sqlite3.Row, item: sqlite3.Row) -> None:
    snapshot = (
        row["generation"],
        item["branch"],
        item["base"],
        item["head"],
        item["tree_id"],
        item["evidence_id"],
    )
    if repo.approved_merge is not None and repo.approved_merge != snapshot:
        raise Blocked("交付范围、代次或回归证据已变化")
    repo.approved_merge = snapshot


def integrate(repo: Registry, row: sqlite3.Row, confirm: int, fd: int) -> int:
    main = repo.main
    with repo.transaction() as db:
        item = ticket(db, row)
        if item["id"] != confirm or not item["evidence_id"]:
            raise Blocked("请核对队首交付号并先执行 regress")
        result = db.execute("SELECT * FROM evidence WHERE id=?", (item["evidence_id"],)).fetchone()
        if not result or result["result"] != "passed" or result["tree_id"] != item["tree_id"]:
            raise Blocked("缺少合并树回归证据")
        if db.execute(
            "SELECT 1 FROM evidence WHERE fingerprint=? AND id>? AND result!='passed'",
            (result["fingerprint"], result["id"]),
        ).fetchone():
            raise Blocked("相同验证后续失败或中断，重新 regress")
        pin_merge(repo, row, item)
    base, head, tree = item["base"], item["head"], item["tree_id"]
    if git(main, "branch", "--show-current") != "master" or git(
        main, "status", "--porcelain", "-uno"
    ):
        raise Blocked("主工作区存在在途修改或分支改变")
    current = git(main, "rev-parse", "HEAD")
    import coord_ci

    if current == base:
        coord_ci.merge_gate(repo, row, base)
        if ancestor(main, head, base):
            raise Blocked("候选已在主线，禁止重复合并")
        if git(main, "merge-tree", "--write-tree", base, head).splitlines()[0] != tree:
            raise Blocked("合并内容改变，重新回归")
        merged = git(
            main,
            "commit-tree",
            tree,
            "-p",
            base,
            "-p",
            head,
            "-m",
            f"merge({row['task']}): 合入已回归的交付 {confirm}",
        )
        if git(main, "rev-parse", "HEAD") != base or clean(repo.root) != head:
            raise Blocked("版本改变，停止合入")
        subprocess.run(
            [
                "git",
                "-C",
                main,
                "merge",
                "--ff-only",
                "--no-autostash",
                "--no-overwrite-ignore",
                merged,
            ],
            check=True,
            pass_fds=(fd,),
        )
    elif git(main, "show", "-s", "--format=%P %T", current) == f"{base} {head} {tree}":
        merged = current  # 上次在 Git 成功与数据库登记之间退出
    else:
        raise Blocked("主线已前进，必须重新 regress")
    if git(main, "rev-parse", "HEAD") != merged or git(main, "rev-parse", "HEAD^{tree}") != tree:
        raise Blocked("实际版本不符，保留现场")
    with repo.transaction() as db:
        db.execute("UPDATE deliveries SET state='merged',merged=? WHERE id=?", (merged, confirm))
        event(db, row, row["owner"], "merged", merged)
        if coord_ci.enabled(repo):
            event(db, row, row["owner"], "push-pending", base + " " + merged)
    print("已合入本机", merged)
    return 0


def reserve(repo: Registry, row: sqlite3.Row, args: argparse.Namespace) -> None:
    if not args.delivery or not args.target or not args.baseline:
        raise Blocked("发布需指定交付号、目标服务和实际基线")
    with repo.transaction() as db:
        item = latest(db, row["branch"])
        if (
            not item
            or item["id"] != args.delivery
            or item["state"] != "merged"
            or git(repo.main, "rev-parse", "refs/heads/master") != item["merged"]
            or clean(repo.root) != item["head"]
        ):
            raise Blocked("仅允许核对最新已合入版本")
        if db.execute("SELECT 1 FROM deployments WHERE state='pending'").fetchone():
            raise Blocked("上次发布结果未核对，禁止重试")
        if db.execute(
            "SELECT 1 FROM deployments WHERE target=? AND delivery=? AND state='deployed'",
            (args.target, args.delivery),
        ).fetchone():
            raise Blocked("该版本已登记部署，请核对实际服务")
        ident = db.execute(
            "INSERT INTO deployments(delivery,target,baseline,state) VALUES(?,?,?,'pending')",
            (args.delivery, args.target, args.baseline),
        ).lastrowid
        event(db, row, row["owner"], "deploy-pending", str(ident))
    print("发布待核验", ident, "目标版本", item["merged"], flush=True)
    args.revision = item["merged"]


def record(
    repo: Registry,
    db: sqlite3.Connection,
    item: sqlite3.Row,
    actor: str,
    args: argparse.Namespace,
) -> None:
    active = db.execute("SELECT * FROM tasks WHERE branch=?", (item["branch"],)).fetchone()
    if active:
        guard(db, active)
    if actor != (active["owner"] if active else item["released_by"]):
        raise Blocked("只允许该交付负责人登记核验")
    if item["merged"] != args.revision:
        raise Blocked("核验版本不匹配")
    if args.stage in ("deployed", "aborted"):
        if db.execute("SELECT 1 FROM jobs WHERE pool='deploy'").fetchone():
            raise Blocked("发布仍在执行")
        cursor = db.execute(
            "UPDATE deployments SET proof=?,state=? WHERE id=? AND delivery=? AND state='pending'",
            (args.proof, args.stage, args.attempt, item["id"]),
        )
        if not cursor.rowcount:
            raise Blocked("请核对待确认的发布尝试编号")
    elif (
        args.stage == "accepted"
        and not db.execute(
            "SELECT 1 FROM deployments WHERE delivery=? AND state='deployed'",
            (item["id"],),
        ).fetchone()
    ):
        raise Blocked("未核实部署版本")
    event(db, item, actor, args.stage, f"{args.revision} {args.proof}")
    print("已登记外部核验记录", args.stage)


def label(value: str) -> str:
    if not re.fullmatch(r"[\w./+-]{1,160}", value):
        raise argparse.ArgumentTypeError("只填写短标识或脱敏证据路径")
    return value


def options(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    for name in ("queue", "history", "evidence"):
        sub.add_parser(name).add_argument("task", type=str.upper, nargs="?")
    for name in ("submit", "withdraw"):
        sub.add_parser(name)
    p = sub.add_parser("handoff")
    p.add_argument("--done", required=True)
    p.add_argument("--next", required=True)
    p.add_argument("--blocker", default="")
    p = sub.add_parser("recycle")
    p.add_argument("delivery", type=int)
    p.add_argument("--confirm")
    p = sub.add_parser("record")
    p.add_argument("delivery", type=int)
    p.add_argument(
        "--stage",
        choices=("ci", "test", "deployed", "aborted", "accepted"),
        required=True,
    )
    p.add_argument("--revision", required=True)
    p.add_argument("--proof", type=label, required=True)
    p.add_argument("--attempt", type=int)
    p = sub.add_parser("integrate")
    p.add_argument("--confirm", type=int, required=True)
    p.add_argument("--resume-seconds", type=int, default=300)
    p.set_defaults(resource="merge", wait=120, command=[])
    for name in ("validate", "regress"):
        p = sub.add_parser(name)
        p.set_defaults(resource="heavy")
        for attr in ("suite", "environment", "config", "sample"):
            p.add_argument("--" + attr, type=label, required=True)
        p.add_argument("--wait", type=int, default=120)
        p.add_argument("--fresh", action="store_true")
        p.add_argument("command", nargs=argparse.REMAINDER)
