"""仅发布独立的 Mac 私网入口，不重建 finintel-demo 内的服务。"""

import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
from http.client import HTTPConnection
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PROJECT = "finintel-mac-tailnet"
WEB = "finintel-demo-web-1"
GATEWAY = PROJECT + "-gateway-1"
SERVE = "http://127.0.0.1:18081"


def output(*args: str) -> str:
    return subprocess.check_output(args, cwd=ROOT, text=True, timeout=20).strip()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def render(host: str, user: str) -> str:
    require(
        bool(re.fullmatch(r"[a-z0-9-]+\.[a-z0-9-]+\.ts\.net", host))
        and bool(re.fullmatch(r"[A-Za-z0-9_.+@-]+", user)),
        "需有效的个人账号和 MagicDNS 主机名",
    )
    return (
        (HERE / "nginx.conf")
        .read_text()
        .replace("@HOST@", host)
        .replace("@USER@", user)
    )


def identity() -> tuple[str, str]:
    state = json.loads(output("tailscale", "status", "--json"))
    node = state["Self"]
    require(
        state["BackendState"] == "Running" and not node.get("Tags"), "需本人设备在线"
    )
    return node["DNSName"].rstrip("."), state["User"][str(node["UserID"])]["LoginName"]


def snapshot() -> tuple[str, str]:
    ids = output(
        "docker",
        "ps",
        "-q",
        "--filter",
        "label=com.docker.compose.project=finintel-demo",
    ).split()
    require(len(ids) == 9, "请核对九服务现场")
    fields = "{{.Name}} {{.Id}} {{.State.StartedAt}} {{.RestartCount}} {{.Image}} {{json .Mounts}}"
    services = sorted(
        output("docker", "inspect", "--format", fields, *ids).splitlines()
    )
    require(
        any(s.startswith("/finintel-demo-collector-1 ") for s in services), "缺少录制器"
    )
    require(any(s.startswith("/" + WEB + " ") for s in services), "缺少 Web")
    image = output("docker", "inspect", "--format", "{{.Config.Image}}", WEB)
    require(
        output("docker", "image", "inspect", "--format", "{{.Id}}", image)
        == output("docker", "inspect", "--format", "{{.Image}}", WEB),
        "Web 镜像标签已改变",
    )
    return hashlib.sha256("\n".join(services).encode()).hexdigest(), image


def preflight(serve: bool) -> tuple[str, str, str]:
    baseline, image = snapshot()
    host, user = identity()
    require(
        not json.loads(output("tailscale", "serve", "status", "--json")),
        "已有 Serve 配置",
    )
    existing = output(
        "docker",
        "ps",
        "-aq",
        "--no-trunc",
        "--filter",
        "label=com.docker.compose.project=" + PROJECT,
    )
    if serve:
        require(
            bool(existing)
            and existing == output("docker", "inspect", "--format", "{{.Id}}", GATEWAY),
            "请核对独立入口",
        )
        require(
            output("docker", "port", GATEWAY, "8081/tcp") == "127.0.0.1:18081",
            "绑定变化",
        )
        require(
            output("docker", "exec", GATEWAY, "cat", "/tmp/nginx.conf")
            == render(host, user).strip(),
            "网关配置变化",
        )
        baseline += existing
    else:
        require(not existing, "入口已存在，请核对")
    conn = HTTPConnection("127.0.0.1", 18081 if serve else 8080, timeout=5)
    headers = (
        {"Host": host, "X-Forwarded-Proto": "https", "Tailscale-User-Login": user}
        if serve
        else {}
    )
    try:
        conn.request("GET", "/api/v1/session", headers=headers)
        response = conn.getresponse()
        require(response.status == 200, f"匿名会话检查失败 {response.status}")
        if serve:
            flags = response.getheader("Set-Cookie", "").lower().split("; ")
            require(
                {"secure", "httponly", "samesite=strict"}.issubset(flags),
                "Cookie 属性不完整",
            )
        session = json.loads(response.read())
        require(
            response.status == 200
            and session.get("password_required") is True
            and session.get("authenticated") is False,
            "本地没有强制密码",
        )
    finally:
        conn.close()
    conf = render(host, user)
    digest = hashlib.sha256((baseline + conf).encode()).hexdigest()
    return digest, image, conf


def gate() -> None:
    subprocess.run(
        [
            sys.executable,
            "-B",
            ROOT / "scripts/check_live_recovery.py",
            "--service",
            "web",
        ],
        check=True,
        cwd=ROOT,
        timeout=30,
    )


def deploy() -> None:
    revision = os.environ["COORD_REVISION"]
    target = os.environ["COORD_TARGET"]
    require(target in ("mac/web-tailnet", "mac/serve"), "目标不符")
    serve = target == "mac/serve"
    require(output("git", "rev-parse", "HEAD") == revision, "主线变化")
    require(
        not output(
            "git",
            "status",
            "--porcelain",
            "--",
            "deploy/tailnet",
            "scripts/check_live_recovery.py",
        ),
        "部署文件不干净",
    )
    gate()
    digest, image, conf = preflight(serve)
    require(os.environ["COORD_BASELINE"] == digest, "基线变化")
    before = snapshot()
    compose = [
        "docker",
        "compose",
        "--env-file",
        "/dev/null",
        "-p",
        PROJECT,
        "-f",
        str(HERE / "compose.yaml"),
    ]
    env = dict(os.environ, GATEWAY_CONF=conf, WEB_IMAGE=image)
    try:
        if serve:
            subprocess.run(
                ["tailscale", "serve", "--bg", "--https=443", SERVE],
                check=True,
                timeout=60,
            )
        else:
            subprocess.run(
                [*compose, "up", "-d", "--no-deps", "--no-build", "--wait", "gateway"],
                env=env,
                check=True,
                cwd=ROOT,
                timeout=60,
            )
    finally:
        require(snapshot() == before, "在用服务变化，请复核")
        print("九服务实例、启动时间、重启次数、镜像和挂载不变")


if __name__ == "__main__":
    if sys.argv[1:] in (["baseline"], ["serve-baseline"]):
        print(preflight(sys.argv[1] == "serve-baseline")[0])
    elif sys.argv[1:] == ["deploy"]:
        with Path("/private/tmp/finintel-demo-deploy.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            deploy()
    else:
        raise SystemExit("baseline 或 deploy")
