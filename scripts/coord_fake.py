"""固定主线提交的独立 Fake TEST 验收。不重建共享栈。"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import coord_ci as ci
import coord_delivery as delivery
from coord_delivery import Blocked

if TYPE_CHECKING:
    from collections.abc import Iterator

    from coord import Registry

# 已完成三镜像构建的本机缓存。只有全部构建输入等价才允许复用。
CACHE_BASE = "0c2246380a1ccb3aed290261f04e353718ff1b82"
INPUTS = (
    "backend",
    "apps/web",
    "config",
    "prompts",
    "schemas",
    "openapi.yaml",
    "deploy/nginx",
    "deploy/docker",
    ".dockerignore",
    "scripts/m101_handoff_client.ts",
    "docs/development/M1-01/handoff.generated.d.ts",
    "docs/design/design-tokens.json",
)
IMAGES = {
    "backend": "sha256:ddedd99b138b667da72e81c7b029588bb03ea3b903dc27d76f040f864e53f6f6",
    "collector": "sha256:b9d7d70b00aec1d3df0a6fdaf9700ee322c8b50bbb16701df615fad1d7430bfb",
    "web": "sha256:2a4824f1affa91ec7d372f26c4ce8de8ffd59f6978d6defe93b312751d6cc244",
}


@contextmanager
def exclusive(root: Path) -> Iterator[None]:
    path = root / "deploy.lock"
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
        mode = os.fstat(file.fileno())
        if (
            not stat.S_ISREG(mode.st_mode)
            or mode.st_uid != os.getuid()
            or path.resolve() != path
            or mode.st_nlink != 1
            or mode.st_mode & 0o002
        ):
            raise Blocked("TEST 部署锁异常")
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Blocked("TEST 正在使用") from exc
        if not os.path.samestat(mode, path.lstat()):
            raise Blocked("TEST 锁发生变化")
        yield


def pin(path: Path, sha: str, actor: str, action: str) -> None:
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise Blocked("需要完整 TEST 提交")
    record = json.dumps([sha, actor])
    if action == "test-pin":
        with path.open("x") as file:
            file.write(record)
    elif action == "test-unpin":
        if path.is_symlink() or path.read_text() != record:
            raise Blocked("验收版本或持有人不符")
        path.unlink()
    elif os.path.lexists(path):
        raise Blocked("TEST 验收已锁定，保留原版本")


def passed(repo: Registry, sha: str) -> None:
    if (
        ci.last_ci() != (sha, True)
        or delivery.git(repo.main, "rev-parse", "HEAD") != sha
        or delivery.git(repo.main, "status", "--porcelain")
    ):
        raise Blocked("目标不在干净主线或完整 CI 尚未通过")


def docker(*args: str, source=None) -> str:
    endpoint = Path("/run/user") / str(os.getuid()) / "docker.sock"
    if not stat.S_ISSOCK(endpoint.lstat().st_mode) or endpoint.stat().st_uid != os.getuid():
        raise Blocked("仅可访问本机 Rootless Docker")
    return subprocess.check_output(
        ["docker", "--host", f"unix://{endpoint}", *args],
        env={"HOME": str(Path.home()), "PATH": os.environ["PATH"]},
        text=True,
        timeout=120 if source is None else 1800,
        stdin=source,
        stderr=subprocess.PIPE,
    ).strip()


def exercise(name: str, image: str) -> None:
    actual = docker("image", "inspect", image, "--format", "{{.Os}}/{{.Architecture}} {{.Id}}")
    if actual != "linux/amd64 " + image:
        raise Blocked("镜像架构或摘要不符")
    command = ["--entrypoint", "sh", image, "-ec", "test -s /usr/share/nginx/html/index.html"]
    if name != "web":
        command = [
            "--entrypoint",
            "python",
            image,
            "-B",
            "-c",
            "from finintel.config.models import RuntimeConfig; import os; "
            "r=RuntimeConfig(mode=os.environ['FININTEL_MODE']); "
            "assert not r.capture_enabled and not r.paid_calls_enabled "
            "and os.environ['FININTEL_REMOTE_ENABLED']=='false'; "
            + (
                "import finintel.main"
                if name == "backend"
                else "import finintel.entrypoints.collector"
            ),
        ]
    docker(
        "run",
        "--rm",
        "--pull",
        "never",
        "--platform",
        "linux/amd64",
        "--read-only",
        "--network",
        "none",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=64m",
        "--memory",
        "512m",
        "--cpus",
        "1",
        "--pids-limit",
        "48",
        "-e",
        "FININTEL_MODE=fake",
        "-e",
        "FININTEL_CAPTURE_ENABLED=false",
        "-e",
        "FININTEL_PAID_CALLS_ENABLED=false",
        "-e",
        "FININTEL_REMOTE_ENABLED=false",
        *command,
    )


def stage(repo: Registry, actor: str, action: str, sha: str) -> None:
    repo.primary()
    if not ci.enabled(repo):
        raise Blocked("仅适用于已交接的 home-dev")
    root = Path.home() / ".local/share/finintel-test"
    marker = repo.directory / "test-pin"
    if action in {"test-pin", "test-unpin"}:
        with exclusive(root):
            if action == "test-pin":
                label = docker(
                    "inspect",
                    "finintel-test-web-1",
                    "--format",
                    '{{index .Config.Labels "com.docker.compose.project.working_dir"}}',
                )
                if label != str(root / sha):
                    raise Blocked("当前 TEST 版本不符")
            pin(marker, sha, actor, action)
        print(action, sha)
        if action == "test-unpin":
            import coord_test

            latest = delivery.clean(repo.main)
            if latest != sha and ci.last_ci() == (latest, True):
                coord_test.run(latest)
        return
    with ci.worker_lock(repo, True, time.monotonic()), exclusive(root):
        pin(marker, sha, actor, action)
        passed(repo, sha)
        candidate(repo, sha)
        passed(repo, sha)
        print("独立 Fake 冒烟通过，保留共享 TEST", sha)


# 仅在明确的 CI 完成事件上推进。未通过绝不调用执行器。
def advance(sha, current, ci_result, cached, build, smoke, save, gate, idle, promote):
    def check():
        if not re.fullmatch("[0-9a-f]{40}", sha) or current() != sha or ci_result() != (sha, True):
            raise Blocked("版本过时或完整 CI 失败")

    check()
    manifest = {}
    for name in ("backend", "collector", "web"):
        check()
        entry = cached(name) or build(sha, name, "linux/amd64")
        if (
            not isinstance(entry, dict)
            or entry.get("revision") != sha
            or entry.get("platform") != "linux/amd64"
            or entry.get("service") != name
            or not re.fullmatch("sha256:[0-9a-f]{64}", str(entry.get("digest", "")))
        ):
            raise Blocked("镜像来源、架构或摘要不符")
        manifest[name] = entry["digest"]
    if len(set(manifest.values())) != len(manifest):
        raise Blocked("服务镜像不能混用")
    check()
    for name, digest in manifest.items():
        smoke(name, digest)
    check()
    save(sha, dict(manifest))
    if promote is None:
        return "candidate"
    with gate():
        check()
        if idle() is not True:
            raise Blocked("TEST 忙或状态不明")
        check()
        promote(sha, dict(manifest))
        return "promoted"


def build_image(sha: str, name: str, arch: str):
    # 从固定提交导出构建所需文件。Docker 不读取开发目录、凭据目录或未跟踪文件。
    suffix = "web" if name == "web" else "backend"
    target = [] if name == "web" else ["--target", "runtime" if name == "backend" else "collector"]
    with tempfile.TemporaryDirectory(prefix="fi-candidate-") as directory:
        iid = Path(directory) / "image.id"
        with tempfile.TemporaryFile() as contents:
            subprocess.run(
                ["git", "archive", "--format=tar", sha, "--", *INPUTS], check=True, stdout=contents
            )
            contents.seek(0)
            docker(
                "build",
                "--platform",
                arch,
                "--pull=false",
                "--iidfile",
                str(iid),
                "-f",
                f"deploy/docker/{suffix}.Dockerfile",
                *target,
                "-",
                source=contents,
            )
        digest = iid.read_text().strip()
    return {"revision": sha, "platform": arch, "service": name, "digest": digest}


def candidate(repo: Registry, sha: str):
    same = not delivery.git(repo.main, "diff", "--name-only", CACHE_BASE, sha, "--", *INPUTS)

    def cache(name):
        if same:
            return {
                "revision": sha,
                "platform": "linux/amd64",
                "service": name,
                "digest": IMAGES[name],
            }
        return None

    manifest = {}

    def save(revision, images):
        manifest.update(images)
        path = repo.directory / ("fake-" + revision + ".json")
        with tempfile.NamedTemporaryFile(mode="w", dir=repo.directory, delete=False) as output:
            json.dump({"commit": revision, "images": images, "platform": "linux/amd64"}, output)
        os.replace(output.name, path)
        print("候选摘要已登记", revision)

    advance(
        sha,
        lambda: delivery.clean(repo.main),
        ci.last_ci,
        cache,
        build_image,
        exercise,
        save,
        None,
        None,
        None,
    )
    return manifest
