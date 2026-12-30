"""本机每日数据库逻辑备份，使用当前录制门禁、发布锁及无网络的临时 PG17。

仅处理当前产生的归档。禁止用本工具向原实例恢复或载入外部提供的归档。
"""

import argparse
import datetime
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess as sp
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import check_live_recovery as g
import worker_rollout as w

UTC = datetime.UTC
package = Path(__file__).resolve().parents[1]
# 交接期只认冻结副本内的独立发布包，不从环境变量、当前目录或用户参数改写目标。
retired = bool(
    re.fullmatch("hs12-backup-[0-9a-f]{40}", package.name)
    and package.parent.parts[-2:] == ("data", "releases")
)
root = package.parents[2] if retired else package
parent = root / "data/finintel-demo/backups"
saved = {}
dbuid = ""


class Protected(Exception):
    """录制保护优先，下个周期重试。"""


def snapshot():
    db, peers = w.inventory("db")
    return {"db": db, "collector": peers["collector"], "worker": peers["worker"]}


def verify_retired(base: Path, release: Path) -> None:
    state = base / ".finintel-coord"
    marker = state / "home-dev-only"
    registry = state / "state.sqlite3"
    if (
        state.resolve() != state
        or os.path.lexists(state / "primary-home-dev")
        or not (base / ".git").is_dir()
        or (base / ".git").is_symlink()
    ):
        raise w.Refused("备份目标不是已交接副本")
    for path, mode in ((marker, 0o600), (registry, 0o400)):
        info = path.lstat()
        if (
            not path.is_file()
            or path.is_symlink()
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or info.st_mode & 0o777 != mode
        ):
            raise w.Refused("交接标记或旧调度库状态异常")
    git = ("git", "-C", str(base))
    revision = marker.read_text().strip()
    if (
        not re.fullmatch("[0-9a-f]{40}", revision)
        or w.output(*git, "branch", "--show-current")
        or w.output(*git, "rev-parse", "HEAD") != revision
        or w.output(*git, "rev-parse", "refs/heads/master") != revision
        or w.output(*git, "rev-parse", "--show-toplevel") != str(base)
    ):
        raise w.Refused("冻结基线不一致")
    for name in (
        "check_live_recovery",
        "worker_backlog",
        "worker_rollout",
        "runtime_baseline",
    ):
        path = f"scripts/{name}.py"
        expected = w.output(*git, "rev-parse", f"{revision}:{path}")
        for folder in {base, release}:
            source = folder / path
            if (
                source.resolve() != source
                or w.output(*git, "hash-object", str(source)) != expected
            ):
                raise w.Refused("备份保护脚本已变化")


def guard():
    if retired:
        verify_retired(root, package)
    elif w.mainline() != root:
        raise w.Refused("备份目标不是当前主线")
    if not g.inspect_recording():
        raise Protected("录制保护未通过")


def safe_target():
    active = snapshot()
    assert active == saved
    assert Path(active["worker"].mounts["/data/backups"]["Source"]) == parent
    assert (
        parent.is_dir()
        and parent.resolve() == parent
        and parent.stat().st_uid == os.getuid()
    )
    assert (
        parent.stat().st_mode & 0o022 == 0
        and shutil.disk_usage(parent).free > 20 * 2**30
    )
    return active


def write(p, d):
    with p.open("x") as f:
        json.dump(d, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())


def read(p):
    return json.loads(p.read_text())


def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def idle():
    x = json.loads(
        g.docker(
            "exec",
            "-i",
            dbuid,
            "psql",
            "-XwAtq",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "postgres",
            "-d",
            "finintel",
            query=g.CHECK,
        )
    )
    if x.get("objects") != []:
        raise Protected("发现受保护对象，暂停本次备份")


def limited(args, stdin, stdout, timeout=85):
    # 仅输出本地验收状态与错误类别，严禁回显数据行
    start = time.monotonic()
    with sp.Popen(args, stdout=stdout, stdin=stdin, stderr=sp.DEVNULL) as p:
        try:
            while p.poll() is None:
                idle()
                if time.monotonic() - start > timeout:
                    raise TimeoutError("备份超时")
                try:
                    p.wait(timeout=1.2)
                except sp.TimeoutExpired:
                    pass
        finally:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except sp.TimeoutExpired:
                    p.kill()
                    p.wait()
        if p.returncode:
            raise RuntimeError("备份或恢复失败")


def now():
    return datetime.datetime.now(UTC).isoformat()


def pexec(key="finintel_backup"):
    return [
        "docker",
        "exec",
        "-i",
        dbuid,
        "psql",
        "-XwAtq",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        key,
        "-d",
        "finintel",
    ]


stats_sql = r"""
SELECT 'rev',version_num FROM finintel.alembic_version;
SELECT 'ext',extname,extversion FROM pg_catalog.pg_extension WHERE extname IN ('pg_trgm','vector') ORDER BY 2;
SELECT 'indices',schemaname,indexname,md5(indexdef) FROM pg_indexes WHERE schemaname IN ('finintel','procrastinate') ORDER BY 2,3;
SELECT format('SELECT %L, count(*) FROM %I.%I', n.nspname||'.'||c.relname,n.nspname,c.relname) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname IN ('finintel','procrastinate') AND c.relkind='r' AND c.relname NOT IN ('local_sessions','auth_sessions') ORDER BY n.nspname,c.relname
\gexec
SELECT 'unhandled',count(*) FROM finintel.media_blobs WHERE state='ready' AND (mime_type IS NULL OR (mime_type NOT LIKE 'video/%' AND mime_type NOT LIKE 'audio/%'));
SELECT 'documents',md5(string_agg(md5(id::text||revision::text||input_hash||body||payload::text),'' ORDER BY id)) FROM finintel.document_versions;
SELECT 'settings',md5(string_agg(md5(key||value::text),'' ORDER BY key)) FROM finintel.settings;
SELECT 'busy',count(*) FROM finintel.backup_runs WHERE state IN ('pending','running');
SELECT 'provider-versions',count(*) FROM finintel.settings WHERE key LIKE 'external_services.credentials.%.published';
SELECT 'format',current_setting('server_version_num');
"""
media_sql = """
SELECT json_build_object('id',id,'type',split_part(mime_type,'/',1),'state',state,'bytes',size_bytes,'sha256',sha256,'in_backup',false) FROM finintel.media_blobs ORDER BY id;
"""


@contextmanager
def export_snapshot():
    p = sp.Popen(pexec(), stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL, text=True)
    try:
        p.stdin.write(
            """BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
 SET LOCAL statement_timeout='6s'; SET LOCAL idle_in_transaction_session_timeout='80s'; SET LOCAL lock_timeout='300ms';
 SELECT pg_export_snapshot(),clock_timestamp();
 """.strip()
            + "\n"
        )
        p.stdin.flush()
        token, ts = p.stdout.readline().strip().split("|")
        assert re.fullmatch("[0-9A-Fa-f]+-[0-9A-Fa-f]+-[0-9]+", token)
        yield token, datetime.datetime.fromisoformat(ts).astimezone(UTC).isoformat()
    finally:
        try:
            p.communicate("ROLLBACK;\n", timeout=3)
        except sp.TimeoutExpired:
            p.terminate()
            p.wait(timeout=4)


def in_snapshot(token, sql):
    proc = sp.run(
        pexec(),
        check=False,
        text=True,
        capture_output=True,
        input=f"""
 BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
 SET TRANSACTION SNAPSHOT '{token}';SET LOCAL statement_timeout='12s';SET LOCAL lock_timeout='300ms';
 {sql}
 COMMIT;
 """,
        timeout=22,
    )
    if proc.returncode:
        raise RuntimeError("无法核对同一快照")
    return proc.stdout.strip().splitlines()


def check_restore(work):
    active = safe_target()
    guard()
    idle()
    proof = read(work / "capture.json")
    path = work / "database.dump"
    assert all(digest(work / file) == h for file, h in proof["sha256"].items())
    expected = (work / "tables.txt").read_text().splitlines()
    img = active["db"].image
    assert re.fullmatch("sha256:[0-9a-f]{64}", img)
    checkdir = work
    rid = "fi-d15-check-" + uuid.uuid4().hex[:10]
    assert not work.is_symlink() and work.resolve().parent == parent
    # stdin 仅为归档。不发布端口，不挂载宿主路径，不启动应用。隔离 PG 使用内存目录。
    prog = (
        r"""
set -eu
umask 077
export PGDATA="$(mktemp -d /var/lib/postgresql/data/verify.XXXXXX)"
export PGHOST=/tmp PGDATABASE=postgres PGUSER=postgres
initdb --auth-local=trust --auth-host=reject -E UTF8 --no-sync --locale=C.UTF-8 </dev/null >/dev/null
pg_ctl -w -t 45 -o "-c listen_addresses='' -c log_min_error_statement=panic -c log_statement=none -c unix_socket_directories=/tmp -c shared_buffers=48MB -c max_wal_size=512MB -c max_parallel_workers=0 -c jit=off -c fsync=off -c synchronous_commit=off -c full_page_writes=off" -l /tmp/pgverify.log start </dev/null >/dev/null
psql -XwAtq -v ON_ERROR_STOP=1 <<'ROLE_SQL'
CREATE ROLE finintel_app NOLOGIN;
CREATE ROLE finintel_collector NOLOGIN;
CREATE ROLE finintel_backup NOLOGIN;
CREATE ROLE finintel_owner NOLOGIN;
CREATE EXTENSION vector;
CREATE EXTENSION pg_trgm;
SELECT 1 / (NOT EXISTS(SELECT 1 FROM pg_namespace WHERE nspname IN ('finintel','procrastinate')))::int AS fresh
\gset
ROLE_SQL
pg_restore --no-owner --exit-on-error --single-transaction --dbname=postgres
psql -XwAtq -v ON_ERROR_STOP=1 <<'META_SQL'
BEGIN READ ONLY;
SELECT 1 / (NOT EXISTS(SELECT 1 FROM finintel.local_sessions) AND NOT EXISTS(SELECT 1 FROM finintel.auth_sessions))::int AS empty
\gset
"""
        + stats_sql
        + """
COMMIT;
META_SQL
pg_ctl -m fast -w -t 45 stop >/dev/null
"""
    )
    args = [
        "docker",
        "run",
        "--pull",
        "never",
        "--rm",
        "--name",
        rid,
        "--network",
        "none",
        "--log-driver",
        "none",
        "--cpus",
        "0.8",
        "--memory=2000m",
        "--memory-swap=2000m",
        "--pids-limit",
        "112",
        "--user",
        "postgres",
        "--security-opt",
        "no-new-privileges",
        "--read-only",
        "--tmpfs",
        "/var/lib/postgresql/data:rw,nosuid,nodev,noexec,mode=1777,size=1610612736",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,mode=1777,size=67108864",
        "--entrypoint",
        "/bin/sh",
        "-i",
        img,
        "-c",
        prog,
    ]
    result = checkdir / (rid + ".txt")
    try:
        with path.open("rb") as fd, result.open("xb") as f:
            limited(args, fd, f, 160)
    finally:
        if g.docker("ps", "--filter", "name=^/" + rid + "$", "-q"):
            sp.run(
                ["docker", "stop", "-t", "2", rid],
                timeout=12,
                stdout=sp.DEVNULL,
                check=True,
            )
    obtained = result.read_text().strip().splitlines()
    if sorted(obtained) != sorted(expected):
        print("不一致", len(set(obtained) ^ set(expected)), "条")
        print(
            "首个差异字段",
            [l.split("|")[0] for l in sorted(set(expected) - set(obtained))[:4]],
        )
        raise RuntimeError("核对失败")
    assert all(digest(work / file) == h for file, h in proof["sha256"].items())
    proof["restore_checked_at"] = now()
    proof["verification"] = "isolated_pg17_logical"
    proof["tables"] = (
        sum(l.startswith(("finintel.", "procrastinate.")) for l in expected) + 2
    )
    proof["indexes"] = sum(l.startswith("indices|") for l in expected)

    print(
        "隔离只读核对通过，表",
        proof["tables"],
        "索引",
        proof["indexes"],
        "临时库不保留",
    )
    idle()
    return proof


def capture():
    guard()
    safe_target()
    folder = Path(
        tempfile.mkdtemp(
            prefix="daily-db-"
            + datetime.datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
            + "-",
            dir=parent,
        )
    )
    assert folder.stat().st_mode & 0o077 == 0

    created = now()
    with export_snapshot() as (token, cut):
        idle()
        stats = in_snapshot(token, stats_sql)
        migration = next(x.split("|")[1] for x in stats if x.startswith("rev|"))
        assert re.fullmatch(r"[A-Za-z0-9_]{1,32}", migration)
        assert any(x.startswith("format|17") for x in stats)
        assert {"unhandled|0", "busy|0"}.issubset(stats)
        (folder / "tables.txt").write_text("\n".join(stats) + "\n")
        records = in_snapshot(token, media_sql)
        assert all(
            json.loads(r)["type"] in ["video", "audio"]
            or json.loads(r)["state"] != "ready"
            for r in records
        )
        (folder / "media.jsonl").write_text("\n".join(records) + "\n")
        idle()
        args = [
            "docker",
            "exec",
            dbuid,
            "pg_dump",
            "-U",
            "finintel_backup",
            "-w",
            "-d",
            "finintel",
            "-Fc",
            "-Z1",
            "--lock-wait-timeout=300ms",
            "--schema=finintel",
            "--schema=procrastinate",
            "--exclude-table-data=finintel.local_sessions",
            "--exclude-table-data=finintel.auth_sessions",
            "--snapshot=" + token,
        ]
        with (folder / "database.dump").open("xb") as fh:
            limited(args, sp.DEVNULL, fh, 65)
            fh.flush()
            os.fsync(fh.fileno())
        idle()
    print("每日导出完成", folder.name, "媒体清单", len(records))
    with (folder / "database.dump").open("rb") as fh:
        result = sp.run(
            ["docker", "exec", "-i", dbuid, "pg_restore", "--list"],
            check=False,
            stdin=fh,
            stdout=sp.PIPE,
            stderr=sp.DEVNULL,
            timeout=25,
        )
    assert result.returncode == 0 and result.stdout.count(b" TABLE DATA ") == len(
        [a for a in stats if a.startswith(("finintel.", "procrastinate."))]
    )
    proof = {
        "version": 1,
        "type": "scheduled_database",
        "id": str(uuid.uuid4()),
        "path": folder.name,
        "snapshot_at": cut,
        "started_at": created,
        "migration": migration,
        "include_av": False,
        "off_device": False,
        "credentials": "encrypted_only",
        "excluded_data": ["local_sessions", "auth_sessions"],
        "media_manifest_rows": len(records),
        "sha256": {
            n: digest(folder / n)
            for n in ["database.dump", "tables.txt", "media.jsonl"]
        },
        "archive_bytes": (folder / "database.dump").stat().st_size,
        "finished_at": now(),
    }
    write(folder / "capture.json", proof)
    print("备份文件和清单校验通过", proof["archive_bytes"], "字节")
    return folder


def disk_target(path, volume):
    if (
        not path.is_absolute()
        or path.resolve(strict=True) != path
        or not path.is_dir()
        or not path.is_relative_to("/Volumes")
        or path.stat().st_dev == parent.stat().st_dev
        or path.stat().st_mode & 0o077
        or path.stat().st_uid != os.getuid()
    ):
        raise ValueError("需要已挂载的独立私有备份目录")
    mount = path
    while mount.parent.stat().st_dev == mount.stat().st_dev and mount != mount.parent:
        mount = mount.parent
    if mount.parent != Path("/Volumes"):
        raise ValueError("无法确认独立挂载")
    info = plistlib.loads(
        sp.check_output(["/usr/sbin/diskutil", "info", "-plist", str(mount)], timeout=8)
    )
    if (
        info.get("Internal") is not False
        or not volume
        or info.get("VolumeUUID") != volume
        or info.get("DiskImage")
        or info.get("VirtualOrPhysical") == "Virtual"
        and not info.get("APFSPhysicalStores")
    ):
        raise ValueError("未能确认外置物理卷")


def replicate(folder, proof, destination, volume):
    disk_target(destination, volume)
    if shutil.disk_usage(destination).free < proof["archive_bytes"] + 2**30:
        raise ValueError("异盘空间不足")
    target = destination / folder.name
    target.mkdir(mode=0o700)
    for name, checksum in proof["sha256"].items():
        idle()
        with (folder / name).open("rb") as src, (target / name).open("xb") as out:
            shutil.copyfileobj(src, out)
            out.flush()
            os.fsync(out.fileno())
        if digest(target / name) != checksum:
            raise ValueError("异盘校验失败")
    disk_target(destination, volume)
    replica = {**proof, "off_device": True, "replica": "read_back_verified"}
    write(target / "manifest.json", replica)
    if read(target / "manifest.json") != replica:
        raise ValueError("异盘清单校验失败")
    return replica


def due():
    sql = """SELECT NOT EXISTS(SELECT 1 FROM finintel.backup_runs WHERE kind='backup' AND
      (state IN ('running','pending') OR (manifest->>'type'='scheduled_database' AND
       ((state='succeeded' AND finished_at > clock_timestamp()-interval '23 hours')
       OR (state='failed' AND finished_at > clock_timestamp()-interval '3 hours')))));"""
    return (
        sp.run(
            pexec(), text=True, capture_output=True, input=sql, timeout=8, check=True
        ).stdout.strip()
        == "t"
    )


def record(proof, state):
    # 所有非固定值来自本次生成的标识、数量、时间和摘要。禁止拼入路径参数。
    payload = json.dumps(proof, sort_keys=True, separators=(",", ":"))
    assert "'" not in payload and "\\" not in payload and len(payload) < 3000
    bid = str(uuid.UUID(proof["id"]))
    assert state in ("failed", "succeeded")
    sql = f"""
    BEGIN; SET LOCAL lock_timeout='250ms'; SET LOCAL statement_timeout='2s';
    INSERT INTO finintel.backup_runs(id,kind,state,manifest,created_at,finished_at)
    SELECT '{bid}'::uuid,'backup','{state}','{payload}'::jsonb,'{proof["started_at"]}'::timestamptz,'{proof["finished_at"]}'::timestamptz
    WHERE NOT EXISTS(SELECT 1 FROM ({g.OBJECTS}) obj)
    AND NOT EXISTS(SELECT 1 FROM finintel.backup_runs WHERE state IN ('pending','running'));
    SELECT 1/EXISTS(SELECT 1 FROM finintel.backup_runs WHERE id='{bid}' AND state='{state}')::int;
    COMMIT;
    """
    sp.run(
        pexec("finintel_app"),
        input=sql,
        text=True,
        capture_output=True,
        timeout=8,
        check=True,
    )


def run(destination=None, volume=None):
    global dbuid, saved
    if not __debug__:
        raise RuntimeError("必须启用安全检查")
    os.umask(0o077)
    with w.locked() as fd:
        guard()
        saved = snapshot()
        dbuid = saved["db"].cid
        if not due():
            return
        start = now()
        try:
            backup = capture()
            proof = check_restore(backup)
            if destination:
                proof = replicate(backup, proof, destination, volume)
            write(backup / "manifest.json", proof)
            safe_target()
            idle()
            w.check_lock(fd)
            record(proof, "succeeded")
            print(
                "每日备份已验证",
                proof["tables"],
                proof["indexes"],
                "异盘",
                proof["off_device"],
            )
        except Protected:
            raise
        except Exception:
            w.check_lock(fd)
            idle()
            record(
                {
                    "type": "scheduled_database",
                    "id": str(uuid.uuid4()),
                    "started_at": start,
                    "finished_at": now(),
                },
                "failed",
            )
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--print-agent", action="store_true", help="生成本机当前登录用户的 launchd 配置"
    )
    parser.add_argument("--destination", type=Path)
    parser.add_argument("--volume-uuid")
    args = parser.parse_args()
    if bool(args.destination) != bool(args.volume_uuid):
        parser.error("异盘目录和卷标识必须同时指定")
    if args.print_agent:
        command = [
            str(root / "backend/.venv/bin/python"),
            "-B",
            str(Path(__file__).resolve()),
        ]
        if args.destination:
            disk_target(args.destination, args.volume_uuid)
            command.extend(
                [
                    "--destination",
                    str(args.destination),
                    "--volume-uuid",
                    args.volume_uuid,
                ]
            )
        sys.stdout.buffer.write(
            plistlib.dumps(
                {
                    "Label": "local.finintel.settings-backup",
                    "WorkingDirectory": str(root),
                    "ProgramArguments": command,
                    "EnvironmentVariables": {
                        "PATH": f"{Path.home()}/.docker/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
                    },
                    "ProcessType": "Background",
                    "RunAtLoad": True,
                    "StartInterval": 1800,
                }
            )
        )
        sys.exit(0)
    try:
        run(args.destination, args.volume_uuid)
    except Protected:
        print("录制保护，顺延备份")
    except (
        OSError,
        ValueError,
        AssertionError,
        RuntimeError,
        sp.SubprocessError,
        w.Refused,
    ) as exc:
        print("备份未完成", type(exc).__name__, file=sys.stderr)
        sys.exit(1)
