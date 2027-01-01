"""本地派单和证据。只在显式启用后写 P3 附表，无执行器或外发通道。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import coord_ci
from coord_delivery import Blocked, git

if TYPE_CHECKING:
    from coord import Registry

Record = dict[str, Any]
PROGRESS = "docs/development/progress.yaml"
TASK = r"[A-Z][A-Z0-9]{0,15}(?:-[A-Z0-9]{1,16}){1,6}"
HS = r"HS-[0-9]{2}(?:-[A-Z0-9]{1,12}){0,3}"
SHA = r"[a-f0-9]{64}"
COMMIT = r"[a-f0-9]{40}"
STAGES = "validation|merge|ci|public|test|production|real"
RESULTS = "passed|failed|blocked|pending"
REASONS = "none|protected|unavailable|missing_sample|failed"
ROLES = "lead|summary|intake"
NOTICE = {"review": "stage", "decision": "decision", "risk": "risk"}


def require(ok: object) -> None:
    if not ok:
        raise Blocked("P3 输入、身份、版本或证据不符，未执行")


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def decode(raw: bytes, limit: int = 1024) -> Record:
    def unique(pairs: list[tuple[str, object]]) -> Record:
        obj = dict(pairs)
        require(len(pairs) == len(obj))
        return obj

    require(0 < len(raw) <= limit)
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise Blocked("P3 输入格式错误") from None
    require(type(data) is dict)
    return data


def fields(data: Record, **spec: str | int) -> None:
    require(data.keys() == spec.keys())
    for name, pattern in spec.items():
        value = data[name]
        if isinstance(pattern, int):
            require(type(value) is int and pattern <= value < 2**63)
        else:
            require(type(value) is str and re.fullmatch(pattern, value))


def windows(raw: bytes, now: int) -> Record:
    data = decode(raw)
    fields(
        data,
        v=1,
        task=HS,
        stage="validation|production|real",
        result=RESULTS,
        evidence_sha256=SHA,
        observed_at=1,
        reason=REASONS,
    )
    require(data["v"] == 1 and data["observed_at"] <= now)
    require((data["result"] == "passed") == (data["reason"] == "none"))
    return data


def enabled(db: sqlite3.Connection) -> bool:
    tables = {
        r[0]
        for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'p3_*'"
        )
    }
    if not tables:
        return False
    require(tables == {"p3_meta", "p3_log"})
    meta = db.execute("SELECT version,active FROM p3_meta").fetchall()
    require(len(meta) == 1 and meta[0][0] == 1 and meta[0][1] in (0, 1))
    return bool(meta[0][1])


def progress_path(paths: list[str]) -> bool:
    return any(p == PROGRESS or PROGRESS.startswith(p + "/") for p in paths)


def endpoint(root: Path) -> str:
    machine = Path("/etc/machine-id").read_text().strip()
    require(re.fullmatch(r"[0-9a-f]{32}", machine))
    return digest(machine + chr(0) + str(root.resolve(strict=True)))


def trust(repo: Registry) -> Record:
    path = repo.directory / "p3-trust.json"
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
        coord_ci.check_file(path, file.fileno())
        data = decode(file.read(65537), 65536)
    require(data.keys() == {"sites", "members", "initial", "relay"})
    require(all(type(part) is dict for part in data.values()))
    sites = data["sites"]
    fields(sites, home=SHA, mac=SHA, windows=SHA)
    require(len(set(sites.values())) == 3 and sites["home"] == endpoint(repo.main))
    fields(data["initial"], lead=SHA, intake=SHA, summary=SHA)
    return data


def binding(policy: Record, actor: str, role: str) -> Record:
    member = policy["members"].get(actor)
    require(type(member) is dict)
    fields(member, role="lead|intake|app|ops", endpoint=SHA, confirmation=SHA)
    site = {"app": "home", "ops": "windows", "lead": "mac", "intake": "mac"}[role]
    require(member["role"] == role and member["endpoint"] == policy["sites"][site])
    return {"actor": actor, **member}


def reference(local: Record, remote: Record, request: Record) -> str:
    return digest(json.dumps([local, remote, request], sort_keys=True, separators=(",", ":")))


def epoch(db: sqlite3.Connection) -> int:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='p3_meta'").fetchone():
        return 0
    enabled(db)
    return db.execute("SELECT epoch FROM p3_meta").fetchone()[0]


def envelope(policy: Record, request: Record, generation: int) -> Record:
    pins = {k: v for k, v in policy.items() if k != "relay"}
    return {
        "epoch": generation,
        "roster": digest(json.dumps(pins, sort_keys=True, separators=(",", ":"))),
        "request": request,
    }


def identify(policy: Record, who: str, ref: str | None, request: Record) -> Record:
    require(os.environ.get("CODEX_THREAD_ID") == who)
    local = binding(policy, digest(who), "app")
    if ref is None:
        return local
    require(re.fullmatch(SHA, ref))
    actor = policy["relay"].get(ref)
    require(type(actor) is str and re.fullmatch(SHA, actor))
    role = policy["members"].get(actor)
    require(type(role) is dict and role.get("role") in ("lead", "intake", "ops"))
    remote = binding(policy, actor, role["role"])
    require(reference(local, remote, request) == ref)
    return remote


def check_claim(
    repo: Registry,
    db: sqlite3.Connection,
    who: str,
    task: str,
    paths: list[str],
    *,
    opening: bool = False,
) -> None:
    if not enabled(db):
        return
    state = snapshot(db)
    order = state["orders"].get(task)
    member = identify(trust(repo), who, None, {})
    require(order and order.get("accepted") and order["binding"] == member)
    if opening:
        body = json.dumps({"op": "opened", "task": task, "accept": order["accepted"]["id"]})
        require(
            not db.execute(
                "SELECT 1 FROM p3_log WHERE actor=? AND body=?", (member["actor"], body)
            ).fetchone()
        )
        db.execute(
            "INSERT INTO p3_log(actor,body,created) VALUES(?,?,?)",
            (member["actor"], body, int(time.time())),
        )
    if progress_path(paths):
        require(state["bindings"]["summary"] == member)


def upgrade(
    repo: Registry, db: sqlite3.Connection, policy: Record, member: Record, active: bool
) -> None:
    base = git(repo.main, "rev-parse", "HEAD")
    coord_ci.require_published(repo, base)
    if coord_ci.enabled(repo):
        require(coord_ci.last_ci() == (base, True))
    actor = member["actor"]
    require(not db.execute("SELECT 1 FROM tasks UNION ALL SELECT 1 FROM jobs").fetchone())
    require(
        not db.execute(
            "SELECT 1 FROM deliveries WHERE state='queued' UNION ALL "
            "SELECT 1 FROM deployments WHERE state='pending'"
        ).fetchone()
    )
    present = enabled(db)
    require(present != active)
    if present:
        require(not snapshot(db)["frozen"])
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='p3_meta'").fetchone():
        require(active)
        db.execute("""CREATE TABLE p3_meta(version INTEGER,active INTEGER,
                   lead TEXT,summary TEXT,intake TEXT,revision INTEGER,
                   initial TEXT,epoch INTEGER)""")
        db.execute("""CREATE TABLE p3_log(id INTEGER PRIMARY KEY,actor TEXT NOT NULL,
                   body TEXT NOT NULL,created INTEGER NOT NULL,UNIQUE(actor,body))""")
        initial = policy["initial"]
        require(initial["lead"] == actor)
        pins = {k: binding(policy, v, "app" if k == "summary" else k) for k, v in initial.items()}
        db.execute(
            "INSERT INTO p3_meta VALUES(1,1,?,?,?,0,?,1)",
            (actor, initial["summary"], initial["intake"], json.dumps(pins)),
        )
    else:
        require(db.execute("SELECT lead FROM p3_meta").fetchone()[0] == actor)
        if not present:
            db.execute("UPDATE p3_meta SET active=1")
        state = snapshot(db)
        require(state["bindings"]["lead"] == member)
        if active:
            for name, pin in state["bindings"].items():
                require(binding(policy, pin["actor"], "app" if name == "summary" else name) == pin)
        db.execute("UPDATE p3_meta SET epoch=epoch+1,active=?", (int(active),))


def snapshot(db: sqlite3.Connection) -> Record:
    """单事务按序折叠。外部证据、独立审核、通知不回写 P1/P2。"""
    if not enabled(db):
        return {}
    roles = dict(db.execute("SELECT lead,summary,intake,revision FROM p3_meta").fetchone())
    pins = json.loads(db.execute("SELECT initial FROM p3_meta").fetchone()[0])
    history = [{"initial": dict(pins)}]
    orders: dict[str, Record] = {}
    notices: dict[int, Record] = {}
    grants: dict[int, Record] = {}
    external = []
    pending: dict[int, Record] = {}
    summary: Record = {"id": 0}
    frozen: Record = {}
    for i, raw, created in db.execute("SELECT id,body,created FROM p3_log ORDER BY id"):
        item = json.loads(raw)
        op = item["op"]
        item.update(id=i, created=created)
        task = item.get("task")
        if op in ("bind", "assign", "hold", "rebind", "accept"):
            history.append(item)
        if op == "bind":
            pins[item["role"]] = item["binding"]
        elif op == "hold":
            orders[task] = {
                **item,
                "owner": "",
                "stages": {},
                "revision": i,
                "status": "undelivered",
            }
        elif op == "assign":
            orders[task] = {**item, "stages": {}, "revision": i, "status": "assigned"}
        elif op == "rebind":
            orders[task].pop("report", None)
            orders[task].pop("accepted", None)
            orders[task].update(
                owner=item["owner"], binding=item["binding"], revision=i, status="assigned"
            )
        elif op == "accept":
            orders[task].update(accepted=item, revision=i, status="accepted")
        elif op == "report":
            orders[task]["stages"].pop(item["stage"], None)
            orders[task].update(revision=i, status=item["result"], report=item)
            pending[i] = item
        elif op == "review":
            order = orders[task]
            order["stages"][item["stage"]] = item
            order.update(revision=i, status=item["result"])
            pending[i] = item
        elif op == "windows":
            external.append(item)
        elif op == "authority":
            grants[i] = item
        elif op == "withdraw":
            grants[item["ref"]]["status"] = item["status"]
        elif op == "freeze":
            frozen = {**item, "ids": list(pending)}
        elif op == "cancel":
            frozen = {}
        elif op == "summary":
            for key in frozen["ids"]:
                del pending[key]
            summary = {**item, "ids": frozen["ids"], "after": frozen["after"]}
            frozen = {}
        elif op == "outcome":
            notices[item["ref"]].update(state=item["state"], revision=i, proof=item["proof"])
        if op in NOTICE:
            notices[i] = {
                "kind": NOTICE[op],
                "task": task,
                "state": "pending",
                "revision": i,
                "source": item["source"],
            }
    for grant in grants.values():
        if grant["status"] == "recorded" and grant["expires"] <= int(time.time()):
            grant["status"] = "expired"
    return {
        "roles": roles,
        "bindings": pins,
        "history": history,
        "orders": orders,
        "notices": notices,
        "authority": grants,
        "external": external,
        "pending": pending,
        "summary": summary,
        "frozen": frozen,
        "batch": batch_key(pending),
    }


def batch_key(pending: dict[int, Record]) -> str:
    return digest(json.dumps(list(pending.values()), sort_keys=True, separators=(",", ":")))


def check_submission(repo: Registry, db: sqlite3.Connection, row: sqlite3.Row, head: str) -> None:
    check_claim(repo, db, row["owner"], row["task"], json.loads(row["paths"]))
    if not progress_path(json.loads(row["paths"])) or not enabled(db):
        return
    if not git(repo.root, "diff", "--name-only", row["base"], head, "--", PROGRESS):
        return
    state = snapshot(db)
    frozen = state["frozen"]
    require(frozen and frozen["task"] == row["task"] and frozen["head"] == head)
    require(state["roles"]["summary"] == digest(row["owner"]))
    require(git(repo.main, "rev-parse", "HEAD:" + PROGRESS) == frozen["before"])


def check_summary(repo: Registry, db: sqlite3.Connection, state: Record, data: Record) -> None:
    frozen = state["frozen"]
    if data["op"] == "freeze":
        fields(
            data,
            op="freeze",
            revision=0,
            task=TASK,
            batch=SHA,
            head=COMMIT,
            before=COMMIT,
            after=COMMIT,
        )
        require(not frozen and state["pending"] and data["batch"] == state["batch"])
        require(data["revision"] == state["summary"]["id"])
        writer = db.execute("SELECT * FROM tasks WHERE task=?", (data["task"],)).fetchone()
        require(writer and digest(writer["owner"]) == state["roles"]["summary"])
        require(PROGRESS in json.loads(writer["paths"]))
        require(
            not db.execute(
                "SELECT 1 FROM deliveries WHERE branch=? AND state!='withdrawn'",
                (writer["branch"],),
            ).fetchone()
        )
        require(git(repo.main, "rev-parse", "refs/heads/" + writer["branch"]) == data["head"])
        require(git(repo.main, "rev-parse", "HEAD:" + PROGRESS) == data["before"])
        require(git(repo.main, "rev-parse", writer["base"] + ":" + PROGRESS) == data["before"])
        require(git(repo.main, "rev-parse", data["head"] + ":" + PROGRESS) == data["after"])
        require(state["summary"].get("after", data["before"]) == data["before"])
        marker = "# COORD-P3 " + data["batch"]
        old = git(repo.main, "show", data["before"])
        new = git(repo.main, "show", data["after"])
        require(marker not in old and new.splitlines().count(marker) == 1)
        require(
            [
                line
                for line in new.splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            ]
            != [
                line
                for line in old.splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            ]
        )
        return
    if data["op"] == "cancel":
        fields(data, op="cancel", ref=1, source=SHA)
        require(frozen and frozen["id"] == data["ref"])
        require(
            not db.execute(
                "SELECT 1 FROM deliveries WHERE task=? AND head=? AND state!='withdrawn'",
                (frozen["task"], frozen["head"]),
            ).fetchone()
        )
        return
    fields(data, op="summary", ref=1, delivery=1, merged=COMMIT)
    require(frozen and frozen["id"] == data["ref"])
    row = db.execute(
        "SELECT * FROM deliveries WHERE id=? AND state='merged'", (data["delivery"],)
    ).fetchone()
    require(row and row["task"] == frozen["task"] and row["head"] == frozen["head"])
    require(row["merged"] == data["merged"])
    require(git(repo.main, "merge-base", row["merged"], "HEAD") == row["merged"])
    require(git(repo.main, "rev-parse", "HEAD:" + PROGRESS) == frozen["after"])
    require(git(repo.main, "rev-parse", row["base"] + ":" + PROGRESS) == frozen["before"])
    require(git(repo.main, "rev-parse", row["merged"] + ":" + PROGRESS) == frozen["after"])
    submit = db.execute(
        "SELECT actor FROM events WHERE branch=? AND action='submit' AND detail=?",
        (row["branch"], str(row["id"])),
    ).fetchone()
    require(submit and digest(submit[0]) == state["roles"]["summary"])


def record(
    repo: Registry, db: sqlite3.Connection, policy: Record, member: Record, data: Record, now: int
) -> int:
    state = snapshot(db)
    require(state)
    roles = state["roles"]
    actor = member["actor"]
    lead = member == state["bindings"]["lead"]
    op = data.get("op")
    require(type(op) is str)
    task = data.get("task")
    require(task is None or type(task) is str)
    orders = state["orders"]
    order = orders.get(task)
    require(not {"sender", "binding"}.intersection(data))
    stored = {**data, "sender": member}
    if op in ("assign", "rebind", "bind"):
        role = data.get("role") if op == "bind" else (order or data).get("project")
        require(role in ("lead", "summary", "intake") if op == "bind" else role in ("ops", "app"))
        require(type(data.get("owner")) is str)
        stored["binding"] = binding(
            policy, data["owner"], "app" if role == "summary" else str(role)
        )
    if op in ("report", "accept") or (op in ("risk", "decision") and not lead):
        require(order and order.get("binding") == member)
    if op == "outcome":
        require(state["bindings"]["intake"] == member)
    if op in ("bind", "assign", "hold", "rebind", "authority", "withdraw", "review", "windows"):
        require(lead)
    body = json.dumps(stored, sort_keys=True, separators=(",", ":"))
    old = None
    if op != "windows":
        old = db.execute("SELECT id FROM p3_log WHERE actor=? AND body=?", (actor, body)).fetchone()
    if old:
        require(
            op
            not in {
                "assign",
                "hold",
                "summary",
                "freeze",
                "cancel",
                "accept",
                "rebind",
                "bind",
                "authority",
                "withdraw",
            }
        )
        return old[0]
    if op == "bind":
        fields(data, op=op, role=ROLES, owner=SHA, revision=0, source=SHA)
        role = data["role"]
        require(lead and roles["revision"] == data["revision"] and roles[role] != data["owner"])
        if role == "summary":
            require(not state["frozen"])
            require(
                not any(
                    progress_path(json.loads(r[0])) for r in db.execute("SELECT paths FROM tasks")
                )
            )
        # role 已由固定枚举限定。
        db.execute(f"UPDATE p3_meta SET {role}=?, revision=revision+1", (data["owner"],))
    elif op in ("assign", "hold"):
        fields(
            data,
            op=op,
            task=TASK,
            project="app|ops",
            **({"owner": SHA} if op == "assign" else {}),
            scope=SHA,
            depends=rf"(?:{TASK}(?:,{TASK})*)?",
            source=SHA,
        )
        deps = data["depends"].split(",") if data["depends"] else []
        require(
            lead and not order and len(deps) == len(set(deps)) and all(d in orders for d in deps)
        )
        require(data["project"] == "app" or re.fullmatch(HS, data["task"]))
        active = db.execute("SELECT owner FROM tasks WHERE task=?", (task,)).fetchone()
        require(not active)
    elif op == "windows":
        require(lead and order and order["project"] == "ops" and order["owner"])
        receipt = windows(
            json.dumps(
                {k: v for k, v in data.items() if k != "op"}, separators=(",", ":")
            ).encode(),
            now,
        )
        # 七字段没有派单代次。只接受单一、仍有效的执行方绑定，不能按到达时间推断。
        assignments = [
            item["id"]
            for item in state["history"]
            if item.get("task") == task and item.get("op") in ("assign", "rebind")
        ]
        try:
            require(len(assignments) == 1)
            require(binding(policy, order["owner"], "ops") == order["binding"])
        except Blocked:
            raise Blocked("Windows 回执来源或派单代次待核，未写入或归并") from None
        for previous in state["external"]:
            if all(previous[key] == value for key, value in receipt.items()):
                if previous["id"] <= assignments[0]:
                    raise Blocked("Windows 历史回执早于派单，待核，未归并")
                return previous["id"]
    elif op in ("rebind", "accept", "report", "review"):
        require(order and order["revision"] == data.get("revision"))
        active = db.execute("SELECT owner FROM tasks WHERE task=?", (task,)).fetchone()
        if op == "rebind":
            fields(data, op=op, task=TASK, revision=1, owner=SHA, source=SHA)
            require(lead and order["owner"] != data["owner"])
            require(not active)
        elif op == "accept":
            fields(data, op=op, task=TASK, revision=1, source=SHA)
            require(actor == order["owner"] and not order.get("accepted"))
            require(not active or digest(active[0]) == actor)
        elif op == "report":
            require(order.get("accepted"))
            fields(
                data,
                op=op,
                task=TASK,
                revision=1,
                stage=STAGES,
                result=RESULTS,
                reason=REASONS,
                until="none|sample|dependency|idle|decision|repair|access",
                source=SHA,
            )
            require(actor == order["owner"] and (not active or digest(active[0]) == actor))
            require(
                (data["result"] == "passed")
                == (data["reason"] == "none")
                == (data["until"] == "none")
            )
            require((data["reason"] == "missing_sample") == (data["until"] == "sample"))
        else:
            fields(
                data,
                op=op,
                task=TASK,
                revision=1,
                stage=STAGES,
                result=RESULTS,
                source=SHA,
            )
            report = order.get("report")
            require(
                lead
                and report
                and report["id"] == data["revision"]
                and report["stage"] == data["stage"]
            )
            if data["result"] == "passed":
                require(report["result"] == "passed")
                for dep in filter(None, order["depends"].split(",")):
                    require(orders[dep]["stages"].get(data["stage"], {}).get("result") == "passed")
    elif op == "authority":
        fields(
            data,
            op=op,
            task=TASK,
            scope=SHA,
            stage=STAGES,
            revision=COMMIT,
            status="recorded|denied",
            expires=1,
            source=SHA,
        )
        require(lead and order and data["scope"] == order["scope"] and data["expires"] > now)
    elif op == "withdraw":
        fields(data, op=op, ref=1, status="revoked|denied", source=SHA)
        require(
            lead
            and data["ref"] in state["authority"]
            and state["authority"][data["ref"]]["status"] == "recorded"
        )
    elif op in ("freeze", "cancel", "summary"):
        require(member == state["bindings"]["summary"])
        check_summary(repo, db, state, data)
    elif op in ("decision", "risk"):
        fields(data, op=op, task=TASK, source=SHA)
        require(order and (lead or actor == order["owner"]))
        for number, notice in state["notices"].items():
            if (notice["task"], notice["kind"], notice["source"]) == (task, op, data["source"]):
                return number
    elif op == "outcome":
        fields(data, op=op, ref=1, revision=1, state="failed|acknowledged", proof=SHA)
        event = state["notices"].get(data["ref"])
        require(
            actor == roles["intake"]
            and event
            and event["state"] != "acknowledged"
            and event["revision"] == data["revision"]
        )
    else:
        raise Blocked("P3 未知操作")
    cursor = db.execute("INSERT INTO p3_log(actor,body,created) VALUES(?,?,?)", (actor, body, now))
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def options(sub: Any) -> None:
    p = sub.add_parser("p3", allow_abbrev=False)
    p.add_argument(
        "operation",
        choices=["identity", "upgrade", "rollback", "show", "record", "windows"],
    )
    p.add_argument("--relay")
    p.add_argument("--confirm", choices=["upgrade", "rollback"])


def run(repo: Registry, who: str, args: argparse.Namespace) -> None:
    repo.primary()
    actor = digest(who)
    op = args.operation
    if op == "identity":
        with repo.connect("ro") as db:
            print(json.dumps({"actor": actor, "endpoint": endpoint(repo.main), "epoch": epoch(db)}))
        return
    if op == "show":
        with repo.connect("ro") as db:
            db.execute("BEGIN")
            print(json.dumps(snapshot(db), ensure_ascii=False))
        return
    data: Record = {}
    if op in ("record", "windows"):
        raw = sys.stdin.buffer.read(1025)
        if op == "windows":
            data = {"op": "windows", **windows(raw, int(time.time()))}
        else:
            data = decode(raw)
            require(data.get("op") != "windows")
    else:
        require(args.confirm == op)
    # 不使用 P1 事务中的清理和补表逻辑，失败不得顺带修改旧库。
    switching = op in ("upgrade", "rollback")
    with (
        coord_ci.worker_lock(repo, switching, time.monotonic()),
        coord_ci.serial(repo),
        repo.connect() as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        policy = trust(repo)
        if switching:
            data = {"op": op, "head": git(repo.main, "rev-parse", "HEAD")}
        member = identify(policy, who, args.relay, envelope(policy, data, epoch(db)))
        if switching:
            upgrade(repo, db, policy, member, op == "upgrade")
            result = op
        else:
            result = str(record(repo, db, policy, member, data, int(time.time())))
    print("P3", result)
