"""本机协调状态投影。只读 SQLite 和 Git，只有 board 命令写入私有 HTML 快照。"""

from __future__ import annotations

import html
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any

Row = dict[str, Any]


RETIRED = "Mac 已交接。请连接 home-dev 的 ~/src/FinIntel-engineering，失联时停止写入。"


def retired(main: Path) -> bool:
    return os.path.lexists(main / ".finintel-coord" / "home-dev-only")


def read(main: Path, *, include_p3: bool = False) -> Row:
    folder = main / ".finintel-coord"
    file = folder / "state.sqlite3"
    if folder.is_symlink() or file.is_symlink():
        raise OSError("协调库路径异常")
    db = sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=1)
    try:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        tasks = [
            dict(t)
            for t in db.execute("""
            SELECT t.task,t.owner,t.goal,t.tree,t.paths,t.branch,t.updated,
                   j.ticket,j.resource,j.running,
                   (SELECT action FROM events WHERE branch=t.branch
                    AND action IN ('handoff','recover') ORDER BY id DESC LIMIT 1) AS last_action
            FROM tasks t LEFT JOIN jobs j USING(task) ORDER BY j.ticket, t.task
        """)
        ]
        deliveries = [
            dict(d)
            for d in db.execute("""
            SELECT d.id,d.task,d.state,d.merged,d.head,e.tests,e.result,
                 (SELECT count(*) FROM deployments p WHERE p.delivery=d.id
                  AND p.state='pending') AS pending
            FROM deliveries d LEFT JOIN evidence e ON e.id=d.evidence_id
            WHERE d.state!='withdrawn' ORDER BY d.state='queued' DESC,d.id DESC
        """)
        ]
        connections = connections_for(db, tasks)
        result: Row = {
            "tasks": tasks,
            "deliveries": deliveries,
            "connections": connections,
        }
        if include_p3:
            from coord_p3 import snapshot

            result["p3"] = snapshot(db)
        return result
    finally:
        db.close()


def connections_for(db: sqlite3.Connection, tasks: list[Row]) -> list[Row]:
    items: list[Row] = []
    active = set()
    for task in tasks:
        active.add(task["owner"])
        kind = "handoff" if task["last_action"] == "handoff" else "joined"
        items.append(
            dict(thread=task["owner"], state=kind, info=task["task"], updated=task["updated"])
        )
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='contacts'").fetchone():
        for c in db.execute("SELECT * FROM contacts ORDER BY updated DESC"):
            if c["thread"] not in active:
                active.add(c["thread"])
                items.append(
                    dict(
                        thread=c["thread"],
                        state=c["state"],
                        info="回执 " + c["receipt"][-8:],
                        updated=c["updated"],
                    )
                )
    for e in db.execute(
        "SELECT actor,task,created FROM events WHERE action='release' ORDER BY id DESC"
    ):
        if e["actor"] not in active:
            active.add(e["actor"])
            items.append(
                dict(thread=e["actor"], state="ended", info=e["task"], updated=e["created"])
            )
    return items


def git(root: Path, *args: str, timeout: float = 2) -> list[str]:
    out = subprocess.check_output(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", root, *args],
        stderr=subprocess.DEVNULL,
        timeout=timeout,
        env={
            k: v
            for k, v in os.environ.items()
            if k not in {"GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"}
        },
    )
    return out.decode("utf-8", "replace").rstrip("\x00").split("\x00") if out else []


def overlaps(a: str, b: str) -> bool:
    def norm(value: str) -> str:
        return unicodedata.normalize("NFC", value.rstrip("/")).casefold() + "/"

    return norm(a).startswith(norm(b)) or norm(b).startswith(norm(a))


def scan(
    main: Path, data: Row, requested: list[str] | None = None, exclude: Path | None = None
) -> None:
    """不扫描发布挂载和失效树。未读到的目录单列，禁止据此推断安全。"""
    managed = {t["tree"] for t in data["tasks"]}
    scopes = {t["task"]: json.loads(t["paths"]) for t in data["tasks"]}
    if requested:
        scopes["本次申请"] = requested
    entries = git(main, "worktree", "list", "--porcelain", "-z")
    changed: list[Row] = []
    unchecked = skipped = inspected = 0
    deadline = time.monotonic() + 8
    for block in "\0".join(entries).split("\0\0"):
        first, *lines = block.split("\0")
        if not first.startswith("worktree "):
            continue
        path = Path(first[9:])
        if str(path) in managed or path == exclude:
            continue
        if (
            any(s.startswith("prunable") for s in lines)
            or main / "data" in path.parents
            or not path.exists()
        ):
            skipped += 1
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0 or path.resolve() != path or not (path / ".git").exists():
            unchecked += 1
            continue
        try:
            records = git(
                path,
                "status",
                "--porcelain=v1",
                "-z",
                "--no-renames",
                "--untracked-files=normal",
                "--ignore-submodules=all",
                timeout=min(remaining, 1.5),
            )
        except (OSError, subprocess.SubprocessError):
            unchecked += 1
            continue
        inspected += 1
        files = [s[3:] for s in records if not s[3:].startswith(".codex-attachments/")]
        if not files:
            continue
        hits = [
            task
            for task, paths in scopes.items()
            if any(overlaps(p, f) for p in paths for f in files)
        ]
        name = next(
            (
                s.removeprefix("branch refs/heads/")
                for s in lines
                if s.startswith("branch refs/heads/")
            ),
            "分离提交",
        )
        changed.append(
            {
                "branch": name,
                "dir": path.parent.name + "/" + path.name,
                "count": len(files),
                "hits": hits,
            }
        )
    data.update(
        changed=sorted(changed, key=lambda r: not r["hits"]),
        inspected=inspected,
        unchecked=unchecked,
        skipped=skipped,
    )


def warn(main: Path, paths: list[str], *, exclude: Path | None = None) -> None:
    data = read(main)
    scan(main, data, paths, exclude)
    hits = [item for item in data["changed"] if "本次申请" in item["hits"]]
    print(
        f"开工检查 · 未登记改动 {len(data['changed'])} 处，范围交叉 {len(hits)} 处，"
        f"未核实 {data['unchecked']} 处。改动可能是历史遗留。",
        file=sys.stderr,
    )
    for item in hits[:8]:
        print(
            "请核对未登记工作树",
            json.dumps(item["branch"], ensure_ascii=False),
            json.dumps(item["dir"], ensure_ascii=False),
            file=sys.stderr,
        )
    if hits or data["unchecked"]:
        print("先核对交叉范围和未核实现场，再动笔。不得接管旧任务。", file=sys.stderr)


def session() -> None:
    """仅返回固定说明及数量。禁止将分支、文件名或任务描述注入会话。"""
    main = Path(__file__).resolve().parents[1]
    try:
        common = git(Path.cwd(), "rev-parse", "--path-format=absolute", "--git-common-dir")
        if not common or Path(common[0].rstrip("\n")).resolve() != main / ".git":
            return
        if retired(main):
            text = RETIRED
        else:
            data = read(main)
            n = len(data["tasks"])
            q = sum(d["state"] == "queued" for d in data["deliveries"])
            text = f"FinIntel 开工检查：已登记 {n} 项，排队合入 {q} 项。未登记的旧任务不在计数内。"
            text += (
                "新任务用 start，已有独立树由原对话在安全时用主工程 coord.py attach。只读不认领。"
            )
    except (OSError, sqlite3.Error, subprocess.SubprocessError):
        text = "FinIntel 协调状态未核实。只读问答可继续，新开发先核对主工作区和协调库。"
    print(
        json.dumps(
            {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}},
            ensure_ascii=False,
        )
    )


def render(data: Row, revision: str) -> str:
    def esc(value: object) -> str:
        return html.escape(str(value))

    def rows(items: list[str], empty: str) -> str:
        return "".join(items) or f'<p class="empty">{empty}</p>'

    def card(title: str, info: str, tag: str, tone: str = "") -> str:
        return (
            f"<article><div><strong>{esc(title)}</strong><p>{esc(info)}</p></div>"
            f'<span class="tag {tone}">{esc(tag)}</span></article>'
        )

    cards = []
    for t in data["tasks"]:
        queue = t["ticket"] is not None
        label = "待接管" if t["last_action"] == "handoff" else "已认领"
        if queue:
            label = f"{t['resource']} #{t['ticket']} · " + ("执行中" if t["running"] else "等待")
        when = datetime.fromtimestamp(t["updated"]).strftime("%m-%d %H:%M")
        detail = f"{t['task']} · 对话 {t['owner'][-8:]} · {when} · {t['branch']}"
        cards.append(card(t["goal"], detail, label, "wait" if queue and not t["running"] else ""))
    history = []
    for d in data["deliveries"]:
        state = "待合入" if d["state"] == "queued" else "已合入"
        proof = f"离线通过 {d['tests']} 项" if d["result"] == "passed" else "待集中回归"
        info = f"#{d['id']} · {(d['merged'] or d['head'])[:8]} · {proof}"
        history.append(
            card(
                d["task"],
                info,
                "发布待核对" if d["pending"] else state,
                "wait" if d["pending"] or not d["merged"] else "ok",
            )
        )
    legacy = [
        card(
            c["branch"],
            f"{c['dir']} · {c['count']} 条改动",
            "范围交叉 · " + ", ".join(c["hits"]) if c["hits"] else "待核对",
            "wait" if c["hits"] else "muted",
        )
        for c in data["changed"]
    ]
    labels = {
        "notified": "已通知 · 待接入",
        "readonly": "已确认只读",
        "conflict": "存在冲突",
        "ended": "任务已结束",
        "joined": "已接入",
        "handoff": "已交接 · 待接管",
    }
    connections = []
    for c in data.get("connections", []):
        when = datetime.fromtimestamp(c["updated"]).strftime("%m-%d %H:%M")
        tone = {"joined": "ok", "readonly": "ok", "ended": "muted"}.get(c["state"], "wait")
        connections.append(
            card("对话 " + c["thread"][-8:], f"{c['info']} · {when}", labels[c["state"]], tone)
        )
    work = []
    if p3 := data.get("p3"):
        stages = {
            "validation": "离线验证",
            "merge": "合入",
            "ci": "CI",
            "public": "公开",
            "test": "TEST",
            "production": "生产",
            "real": "真实验收",
        }
        labels_p3 = {
            "passed": "通过",
            "failed": "失败",
            "pending": "待验",
            "blocked": "阻塞",
        }
        reasons = {
            "none": "无",
            "protected": "保护中",
            "unavailable": "不可用",
            "missing_sample": "待自然样本",
            "failed": "失败",
        }
        until = {
            "none": "无",
            "sample": "自然样本",
            "dependency": "依赖完成",
            "idle": "空闲窗口",
            "decision": "决策",
            "repair": "修复",
            "access": "权限恢复",
        }
        events = {"risk": "实质风险", "decision": "待决策", "stage": "阶段交付"}
        rights = {"expired": "到期", "recorded": "已登记", "denied": "拒绝", "revoked": "撤销"}
        for task, order in p3["orders"].items():
            if order["status"] == "undelivered":
                work.append(card(task, order["project"] + " · 待送达", f"登记 #{order['id']}"))
                continue
            info = [f"负责人 {order['owner'][:8]} · 依赖 {order['depends'] or '无'}"]
            info.append(f"已接单 #{order['accepted']['id']}" if order.get("accepted") else "待接单")
            if report := order.get("report"):
                info.append(
                    f"回执 #{report['id']} {stages[report['stage']]} {labels_p3[report['result']]} "
                    f"· 证据 {report['source'][:12]} · {reasons[report['reason']]}"
                    f" · 解除条件 {until[report['until']]}"
                )
            for name, evidence in order["stages"].items():
                info.append(
                    f"{stages[name]} {labels_p3[evidence['result']]} #{evidence['id']} "
                    f"证据 {evidence['source'][:12]}"
                )
            work.append(card(task, " · ".join(info), f"派单 #{order['id']}"))
        for evidence in p3["external"]:
            work.append(
                card(
                    evidence["task"],
                    f"Windows {stages[evidence['stage']]} "
                    f"{labels_p3[evidence['result']]} · {reasons[evidence['reason']]}"
                    f" · {evidence['evidence_sha256'][:12]}",
                    "仅外部证据",
                    "muted",
                )
            )
        for i, grant in p3["authority"].items():
            work.append(
                card(
                    grant["task"],
                    f"授权记录 #{i} · {stages[grant['stage']]} · {rights[grant['status']]}"
                    f" · {grant['revision'][:8]}",
                    "不作审批",
                    "muted",
                )
            )
        for i, event in p3["notices"].items():
            if event["state"] != "acknowledged":
                work.append(
                    card(
                        event["task"],
                        f"事件 #{i} · {events[event['kind']]} · {event['source'][:12]}",
                        "失败待重试" if event["state"] == "failed" else "待发送",
                        "wait",
                    )
                )
        if batch := p3["frozen"]:
            work.append(
                card(
                    f"冻结批次 #{batch['id']}",
                    f"{batch['task']} · {batch['head'][:12]} · 回执 {batch['ids']}",
                    "待确认",
                    "wait",
                )
            )
        work.append(
            card(
                "进度汇总",
                f"最近回执 #{p3['summary']['id']}",
                f"待汇总 {len(p3['pending'])} 条",
            )
        )
    values = {
        "dispatch": (
            '<section style="margin-top:20px"><h2>派单与阶段核验</h2>'
            '<p class="note">仅显示人工记录。未列阶段尚未核验，不能代替实际门禁。</p>'
            + "".join(work)
            + "</section>"
        )
        if work
        else "",
        "connections": rows(connections, "暂无接入或通知记录。"),
        "time": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z"),
        "head": esc(revision[:8]),
        "tasks": len(cards),
        "running": sum(t["running"] == 1 for t in data["tasks"]),
        "waiting": sum(t["running"] == 0 for t in data["tasks"]),
        "pending": sum(d["state"] == "queued" for d in data["deliveries"]),
        "legacy": len(legacy),
        "checked": data["inspected"],
        "unknown": data["unchecked"],
        "skipped": data["skipped"],
        "active": rows(cards, "当前没有登记任务。"),
        "queue": rows(history, "还没有交付记录。"),
        "changes": rows(legacy, "已检查的工作树未发现未登记改动。"),
    }
    template = Path(__file__).with_name("coord_board.html").read_text(encoding="utf-8")
    return template % values


def board(main: Path) -> Path:
    data = read(main, include_p3=True)
    scan(main, data)
    page = render(data, git(main, "rev-parse", "HEAD")[0])
    target = main / ".finintel-coord" / "board.html"
    with tempfile.NamedTemporaryFile(
        dir=target.parent, mode="w", encoding="utf-8", delete=False
    ) as f:
        f.write(page)
    os.replace(f.name, target)
    return target


if __name__ == "__main__" and sys.argv[1:] == ["session"]:
    session()
