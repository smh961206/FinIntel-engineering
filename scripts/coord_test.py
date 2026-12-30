"""仅在 home-dev 双端确认后更新共享 Fake TEST。无后台服务、无外部通知。"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import check_live_recovery as live
import coord
import coord_ci as ci
import coord_delivery as delivery
import coord_fake as fake
import m004_integration_check as sample
import worker_rollout as workers
from coord_delivery import Blocked

ROOT = Path.home() / ".local/share/finintel-test"
PROJECT = "finintel-test"
URL = "http://127.0.0.1:18080"
FILES = ("compose.yaml", "deploy/test.compose.yaml", "deploy/nginx/test.conf", ".env.example")
APPS = ("api", "scheduler", *workers.WORKERS, "collector", "web")
FIXED = ("db", "migrate", "recover")
LEGACY = "df96a50dbd04ec46b8ad028dea44cd31360fbbce"


def require(ok, reason):
    if not ok:
        raise Blocked(reason)


def kind(service):
    return service if service in ("collector", "web") else "backend"


def check_config(revision):
    require(re.fullmatch("[a-f0-9]{40}", revision), "非法 TEST 版本")
    require(ROOT.resolve() == ROOT and ROOT.is_dir(), "TEST 目录异常")
    folder = ROOT / revision
    require(folder.resolve() == folder, "禁止重定向 TEST 目录")
    return folder


def files(revision, *, create=False):
    folder = check_config(revision)
    # 旧版本带有初次部署补丁，按已审核的等效版本校验。配置或迁移变化须另审。
    if revision != LEGACY:
        require(
            not delivery.git(
                Path.cwd(),
                "diff",
                "--name-only",
                fake.CACHE_BASE,
                revision,
                "--",
                *FILES,
                "backend/alembic",
            ),
            "配置或迁移变化，需单独核验",
        )
    fresh = create and not folder.exists()
    if fresh:
        folder.mkdir(mode=0o700)
    for name in FILES:
        path = folder / name
        require(path.resolve() == path, "部署文件路径异常")
        expected = subprocess.check_output(["git", "show", f"{fake.CACHE_BASE}:{name}"])
        if fresh:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as dest:
                dest.write(expected)
        require(path.is_file() and path.read_bytes() == expected, "TEST 配置漂移 " + name)
    return folder


@dataclass(frozen=True)
class Instance:
    cid: str
    image: str
    folder: str
    started: str
    restarts: int
    mounts: tuple
    health: str


def inventory():
    ids = fake.docker(
        "ps", "-aq", "--no-trunc", "--filter", "label=com.docker.compose.project=" + PROJECT
    ).split()
    require(len(ids) == len(APPS + FIXED), "TEST 实例数量变化")
    fmt = (
        '{{.Id}} {{.Image}} {{index .Config.Labels "com.docker.compose.service"}} '
        '{{index .Config.Labels "com.docker.compose.project.working_dir"}} '
        "{{.State.StartedAt}} {{.RestartCount}} {{.State.Status}}:{{.State.ExitCode}}:"
        '{{if eq .State.Status "running"}}{{.State.Health.Status}}{{end}} {{json .Mounts}}'
    )
    result = {}
    for line in fake.docker("inspect", "--format", fmt, *ids).splitlines():
        cid, image, service, folder, start, count, health, raw = line.split(" ", 7)
        mounts = []
        for mount in json.loads(raw):
            if mount["Type"] == "bind":
                src = Path(mount["Source"])
                require(src.resolve().is_relative_to(ROOT), "非 TEST 挂载")
            elif mount["Type"] == "volume":
                require(
                    (service, mount["Name"], mount["Destination"], mount["RW"])
                    in {
                        ("db", PROJECT + "_pgdata", "/var/lib/postgresql/data", True),
                        ("api", PROJECT + "_auth_socket", "/run/finintel-auth", False),
                        ("collector", PROJECT + "_auth_socket", "/run/finintel-auth", True),
                    },
                    "非 TEST 卷",
                )
            mounts.append((mount["Destination"], mount["Source"], mount["RW"]))
        require(cid in ids and re.fullmatch("sha256:[0-9a-f]{64}", image), "实例标识异常")
        result[service] = Instance(
            cid, image, folder, start, int(count), tuple(sorted(mounts)), health
        )
    require(set(result) == set(APPS + FIXED), "TEST 服务集合变化")
    require(
        any(src.endswith("/finintel-test_pgdata/_data") for _, src, _ in result["db"].mounts),
        "TEST 数据卷异常",
    )
    require(
        fake.docker("port", result["web"].cid, "8080/tcp") == "127.0.0.1:18080", "TEST 回环地址异常"
    )
    for network in ("database", "frontend", "egress"):
        require(
            fake.docker("network", "inspect", PROJECT + "_" + network, "--format", "{{.Internal}}")
            == "true",
            "TEST 网络不符",
        )
    return result


def healthy(snapshot):
    for service, instance in snapshot.items():
        expected = "exited:0:" if service in ("migrate", "recover") else "running:0:healthy"
        require(instance.health == expected, "TEST 服务未就绪 " + service)


def business(smoke=False):
    with sample.httpx.Client(base_url=URL, trust_env=False, timeout=10) as client:
        require("TEST · 测试环境" in client.get("/").raise_for_status().text, "缺少 TEST 标识")
        info = client.get("/api/v1/health").raise_for_status().json()
        parts = {item["name"]: item["status"] for item in info["components"]}
        require(
            info["status"] == "ok"
            and parts.get("business_runtime") == "ready:fake"
            and parts.get("runtime") == "mode:fake,capture:off,paid:off,remote:off",
            "Fake 运行状态不符",
        )
    if smoke:
        session = sample._session(URL, URL)
        try:
            key = "ci2-" + secrets.token_hex(16)
            first = sample._create_fake_task(session, URL, key=key, work_ms=120)["task_id"]
            sample._wait_task(session, first, states={"SUCCESS"}, timeout=30)
            second = sample._create_fake_task(session, URL, key=key, work_ms=120)["task_id"]
            require(first == second, "合成任务幂等复核失败")
        finally:
            session.close()


def guard(snapshot):
    live.PROJECT = PROJECT
    require(live.target() == snapshot["db"].cid[:12], "TEST 数据库身份异常")
    with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink):
        require(live.inspect_recording(), "存在录制保护对象")
    counts = workers.output(
        "docker",
        "exec",
        "-i",
        snapshot["db"].cid,
        "psql",
        "-XwAtq",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        "postgres",
        "-d",
        "finintel",
        stdin="""BEGIN READ ONLY;
SET LOCAL ROLE finintel_app;
SET LOCAL statement_timeout='4s';
SELECT (SELECT count(*) FROM finintel.tasks
 WHERE state NOT IN ('SUCCESS','PARTIAL_SUCCESS','FAILED','CANCELLED')),
(SELECT count(*) FROM finintel.task_attempts WHERE state='RUNNING'),
(SELECT count(*) FROM finintel.usage_reservations WHERE state NOT IN ('released','settled'));
COMMIT;""",
    )
    require(counts == "0|0|0", "TEST 有积压、在途任务或未结费用")


def compose(folder, service, image):
    # Compose 使用专用本地标签，不覆盖任何已存在的其他镜像。
    tag = "test-ci2-" + image.removeprefix("sha256:")
    ref = "finintel-" + kind(service) + ":" + tag
    found = fake.docker("image", "ls", "--no-trunc", "--quiet", ref)
    require(not found or found == image, "TEST 标签已占用")
    if not found:
        fake.docker("image", "tag", image, ref)
    require(fake.docker("image", "inspect", ref, "--format", "{{.Id}}") == image, "本地镜像漂移")
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(Path.home()),
        "FININTEL_PORT": "18080",
        "FININTEL_IMAGE_TAG": tag,
        "FININTEL_DATA_DIR": str(ROOT / "data"),
        "FININTEL_SECRET_DIR": str(ROOT / "app-keys"),
        "TEST_DB_SECRET_DIR": str(ROOT / "pg-keys"),
    }
    command = [
        "docker",
        "--host",
        f"unix:///run/user/{os.getuid()}/docker.sock",
        "compose",
        "-p",
        PROJECT,
        "--env-file",
        ".env.example",
        "-f",
        FILES[0],
        "-f",
        FILES[1],
    ]
    subprocess.run(
        [*command, "config", "--quiet"],
        cwd=folder,
        env=env,
        check=True,
        capture_output=True,
        timeout=20,
    )
    return env, [
        *command,
        "up",
        "-d",
        "--no-deps",
        "--no-build",
        "--pull",
        "never",
        "--wait",
        "--wait-timeout",
        "120",
        service,
    ]


def switch(before, service, folder, image):
    require(service in APPS and folder == check_config(folder.name), "超出 TEST 范围")
    old = before[service]
    env, command = compose(folder, service, image)
    require(check_config(folder.name) == folder, "部署目录变化")
    guard(before)
    worker = service in workers.WORKERS
    owner = secrets.token_hex(16)
    drained = False
    try:
        if worker:
            wid = workers.running(old.cid)
            workers.control(old.cid, "drain", "--owner", owner, "--timeout", "30", timeout=40)
            drained = True
            workers.drained(old.cid, owner, wid)
            workers.quiescent(before["db"].cid, wid)
        require(inventory() == before, "切换前实例变化")
        guard(before)
        subprocess.run(command, cwd=folder, env=env, capture_output=True, check=True, timeout=180)
    except Exception:
        if drained and inventory()[service] == old:
            workers.drained(old.cid, owner, wid)
            workers.control(old.cid, "resume", "--owner", owner)
            require(workers.running(old.cid) == wid, "旧实例恢复接单失败")
        raise
    after = inventory()
    require(all(after[s] == before[s] for s in before if s != service), "其他实例已变化")
    obj = after[service]
    require(
        obj.folder == str(folder) and obj.image == image and obj.health == "running:0:healthy",
        "切换结果异常 " + service,
    )
    if service != "web":
        require(obj.mounts == old.mounts, "TEST 持久挂载已变化")
    if worker:
        workers.running(obj.cid)
    return after


def baseline(repo, before):
    healthy(before)
    previous = Path(before["web"].folder).name
    check_config(previous)
    if previous == LEGACY:
        expected = {
            "web": "sha256:0c7fa7a0d69bf8334f45ddc35b9b47e6cc40f5e14d1141d6da44de801220af34",
            "collector": "sha256:307fba4a59e09c63cf3613d2057473f050b91e06fd73902bdf40929ada1f1add",
            "backend": "sha256:d0f6dc96e33b26b938555ed41e36446b3c0dfd55932c319a1738e7c93965d72f",
        }
    else:
        expected = json.loads((repo.directory / ("fake-" + previous + ".json")).read_text())[
            "images"
        ]
        with repo.connect("ro") as db:
            require(
                db.execute(
                    "SELECT 1 FROM deployments d JOIN deliveries t ON t.id=d.delivery "
                    "WHERE d.target=? AND d.state='deployed' AND t.merged=?",
                    (PROJECT, previous),
                ).fetchone(),
                "缺少上一次 TEST 成功记录",
            )
    for directory in {before[s].folder for s in APPS}:
        require(str(files(Path(directory).name)) == directory, "回退目录不符")
    for s in APPS:
        image = before[s].image
        require(
            image == expected[kind(s)],
            "旧 TEST 镜像漂移 " + s,
        )
    for image in {before[s].image for s in APPS}:
        require(
            fake.docker("image", "inspect", image, "--format", "{{.Os}}/{{.Architecture}} {{.Id}}")
            == "linux/amd64 " + image,
            "旧摘要不可用",
        )
    guard(before)
    business()
    for s in workers.WORKERS:
        workers.running(before[s].cid)
    return previous


def rollout(before, folder, images, attempted):
    current = before
    for s in APPS:
        image = images[kind(s)]
        if before[s].image != image or (s == "web" and before[s].folder != str(folder)):
            attempted.append(s)
            current = switch(current, s, folder, image)
    healthy(current)
    for s in workers.WORKERS:
        workers.running(current[s].cid)
    business(True)
    guard(current)
    require(inventory() == current, "验收时实例漂移")


def recover(before, folder, images, attempted):
    current = inventory()
    for s in before:
        if current[s] != before[s]:
            require(
                s in attempted
                and current[s].folder == str(folder)
                and current[s].image == images[kind(s)],
                "恢复目标身份不明",
            )
    for s in reversed(attempted):
        old = before[s]
        if old != current[s]:
            current = switch(current, s, files(Path(old.folder).name), old.image)
    healthy(current)
    for s, old in before.items():
        actual = current[s]
        require(
            (old.image, old.folder, old.mounts) == (actual.image, actual.folder, actual.mounts),
            "回退复核失败",
        )
    guard(current)
    for s in workers.WORKERS:
        workers.running(current[s].cid)
    business(True)
    require(inventory() == current, "恢复后漂移")


def confirmed(repo, sha):
    require(re.fullmatch("[0-9a-f]{40}", sha) and ci.enabled(repo), "仅限已交接主线")
    repo.primary()
    require(delivery.clean(repo.main) == sha, "主线已变化")
    with repo.connect("ro") as db:
        item = db.execute(
            "SELECT * FROM deliveries WHERE state='merged' AND merged=? AND recycled=1", (sha,)
        ).fetchone()
        require(item and item["released_by"], "尚未完成交付收尾")
        event = db.execute(
            "SELECT action,detail FROM events WHERE branch=? AND actor=? "
            "AND action LIKE 'push-%' ORDER BY id DESC LIMIT 1",
            (item["branch"], item["released_by"]),
        ).fetchone()
        require(
            event and event["action"] == "push-confirmed" and event["detail"].endswith(" " + sha),
            "未确认 GitHub 同步",
        )
    return item


def notify(repo, item, state, previous, images, services):
    data = dict(
        revision=item["merged"],
        previous=previous,
        state=state,
        images=images,
        services=services,
        delivery=item["id"],
        at=int(time.time()),
    )
    path = repo.directory / "test-events.jsonl"
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600), "a"
    ) as stream:
        print(json.dumps(data), file=stream, flush=True)
        os.fsync(stream.fileno())
    labels = {
        "ready": "TEST 可体验，健康与合成任务幂等检查通过",
        "pinned": "TEST 验收锁生效，已保留原版本",
        "restored": "TEST 更新失败，已复验上个版本",
        "unknown": "TEST 恢复结果不明，保留待核验并阻止后续切换",
        "pending": "开始逐服务更新 TEST",
    }
    print(labels[state], item["merged"], previous, flush=True)


def promote(repo, item, images):
    sha = item["merged"]
    marker = repo.directory / "test-pin"
    fake.pin(marker, sha, "", "fake-stage")
    folder = files(sha, create=True)
    before = inventory()
    previous = baseline(repo, before)
    if previous == sha:
        print("已是当前 TEST 版本", sha)
        return
    fake.passed(repo, sha)
    actor = coord.owner()
    with repo.transaction() as db:
        require(
            not db.execute("SELECT 1 FROM deployments WHERE state='pending'").fetchone()
            and not db.execute("SELECT 1 FROM jobs WHERE pool='deploy'").fetchone(),
            "存在在途发布或未核销记录",
        )
        attempt = db.execute(
            "INSERT INTO deployments(delivery,target,baseline,state) VALUES(?,?,?,'pending')",
            (item["id"], PROJECT, previous),
        ).lastrowid
        delivery.event(db, item, actor, "deploy-pending", str(attempt))
    attempted = []
    notify(repo, item, "pending", previous, images, attempted)
    try:
        rollout(before, folder, images, attempted)
        fake.passed(repo, sha)
        state = "ready"
    except Exception as exc:
        print("TEST 检查失败", type(exc).__name__, attempted[-1:], flush=True)
        try:
            recover(before, folder, images, attempted)
            state = "restored"
        except Exception:
            notify(repo, item, "unknown", previous, images, attempted)
            raise Blocked("未能核实恢复，禁止盲重试") from None
    with repo.transaction() as db:
        outcome = "deployed" if state == "ready" else "aborted"
        require(
            db.execute(
                "UPDATE deployments SET state=?,proof=? WHERE id=? AND state='pending'",
                (outcome, "fake-" + state + "-" + sha, attempt),
            ).rowcount
            == 1,
            "发布记录变化",
        )
        delivery.event(db, item, actor, outcome, sha + " fake-" + state)
    notify(repo, item, state, previous, images, attempted)
    require(state == "ready", "更新失败，TEST 已恢复")


def follow(repo, sha):
    confirmed(repo, sha)
    deadline = time.monotonic() + 1800
    while True:
        current, passed = ci.last_ci()
        if current == sha:
            require(passed, "完整 CI 失败，TEST 未切换")
            break
        require(
            time.monotonic() < deadline and delivery.git(repo.main, "rev-parse", "HEAD") == sha,
            "等待完整 CI 超时或主线变化，TEST 未切换",
        )
        time.sleep(5)
    with ci.worker_lock(repo, True, deadline):
        fake.passed(repo, sha)
        images = fake.candidate(repo, sha)
        with ci.serial(repo), fake.exclusive(ROOT):
            item = confirmed(repo, sha)
            fake.passed(repo, sha)
            marker = repo.directory / "test-pin"
            if os.path.lexists(marker):
                require(not marker.is_symlink(), "验收锁异常")
                previous, _ = json.loads(marker.read_text())
                require(re.fullmatch("[0-9a-f]{40}", previous), "验收锁版本异常")
                notify(repo, item, "pinned", previous, images, [])
                return
            promote(repo, item, images)


def run(sha):
    # check_live_recovery 和 Worker 工具沿用已配对的本机 rootless 上下文。
    env = {k: os.environ[k] for k in ("HOME", "PATH", "CODEX_THREAD_ID") if k in os.environ}
    os.environ.clear()
    os.environ.update(env)
    require(
        live.docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
        == f"unix:///run/user/{os.getuid()}/docker.sock",
        "Docker 上下文不符",
    )
    follow(coord.Registry(), sha)


if __name__ == "__main__":
    try:
        run(sys.argv[1])
    except Exception as error:
        print(
            "TEST 未通过",
            str(error) if isinstance(error, Blocked) else type(error).__name__,
            file=sys.stderr,
        )
        sys.exit(2)
