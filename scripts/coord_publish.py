"""由原负责人在 home-dev 主目录直接推送已审 master，并在本机衔接 TEST。"""

from __future__ import annotations

import argparse
import os
import re
import subprocess as sp
import sys
import time

URL = "https://github.com/smh961206/FinIntel-engineering.git"
TARGET = "git@github.com:smh961206/FinIntel-engineering.git"
REF = "refs/heads/master"
SSH = (
    "/usr/bin/ssh -F /dev/null -i ~/.ssh/finintel_deploy "
    "-o UserKnownHostsFile=~/.ssh/finintel_known_hosts -o GlobalKnownHostsFile=/dev/null "
    "-o StrictHostKeyChecking=yes -o UpdateHostKeys=no -o IdentitiesOnly=yes "
    "-o IdentityAgent=none -o BatchMode=yes -o ForwardAgent=no "
    "-o ClearAllForwardings=yes -o ConnectTimeout=10 -o ServerAliveInterval=10 "
    "-o ServerAliveCountMax=3"
)


class Temporary(RuntimeError):
    """仅表示可按原范围重新核实的短暂故障。"""


def transient(stderr):
    text = stderr.lower()
    if any(
        word in text
        for word in (
            b"permission denied",
            b"authentication",
            b"protected branch",
            b"approval",
            b"non-fast-forward",
            b"host key",
            b"access denied",
            b"forbidden",
            b"repository rule",
            b"error: 403",
            b"error: 401",
            b"not authorized",
            b"denied",
            b"prohibited",
            b"unauthorized",
            b"policy",
        )
    ):
        return False
    return any(
        word in text
        for word in (
            b"connection closed by",
            b"connection reset",
            b"connection timed out",
            b"connection refused",
            b"temporary failure in name resolution",
            b"remote end hung up unexpectedly",
            b"temporarily unavailable",
            b"service unavailable",
            b"error: 503",
            b"error: 502",
            b"error: 504",
            b"broken pipe",
        )
    )


def require(valid, reason):
    if not valid:
        raise RuntimeError(reason)


def run(command, cwd, env):
    result = sp.run(
        command,
        cwd=cwd,
        env=env,
        stdin=sp.DEVNULL,
        capture_output=True,
        timeout=120,
        check=False,
    )
    if result.returncode and transient(result.stderr):
        raise Temporary("传输暂不可用")
    require(result.returncode == 0, "Git 命令失败，请核对身份及远端状态")
    return result.stdout.decode().strip()


def read_master(git, url):
    remote = git("ls-remote", "--refs", "--exit-code", url, REF).split()
    require(
        len(remote) == 2 and remote[1] == REF and re.fullmatch("[0-9a-f]{40}", remote[0]),
        "无法核对远端 master",
    )
    return remote[0]


def refresh_tracking(git, head):
    # 公开回执已生效。刷新不改工作区、标签或其他分支，也不进入重推循环。
    try:
        git(
            "fetch",
            "--no-tags",
            "--no-recurse-submodules",
            "--no-write-fetch-head",
            "origin",
            REF + ":refs/remotes/origin/master",
        )
        require(git("rev-parse", "refs/remotes/origin/master") == head, "跟踪版本不一致")
    except (RuntimeError, sp.SubprocessError, OSError):
        print("GitHub 已确认，origin/master 刷新未核实，请单独检查", file=sys.stderr)


def send(git, url, base, head, confirm, *, destination):
    git("merge-base", "--is-ancestor", base, head)
    git("fsck", "--connectivity-only", "--no-dangling", head)
    actual = read_master(git, url)
    require(actual in (base, head), "审查后远端已更新")
    confirm()
    if actual != head:
        git("push", "--no-follow-tags", "--recurse-submodules=no", destination, head + ":" + REF)
    require(read_master(git, url) == head, "推送后回读不一致")


def sync_once(number, base, head):
    import contextlib

    import coord
    import coord_ci as ci
    import coord_delivery as delivery
    from coord_delivery import Blocked

    actor = coord.owner()
    repo = coord.Registry()
    repo.primary()
    require(ci.enabled(repo), "仅限已交接主线")

    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": os.environ["HOME"],
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/bin/false",
        "SSH_ASKPASS": "/bin/false",
        "GIT_SSH_COMMAND": SSH,
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_ALLOW_PROTOCOL": "ssh:https",
    }

    def git(*args):
        return run(
            [
                "git",
                "-c",
                "http.followRedirects=false",
                "-c",
                "remote.origin.pushurl=" + TARGET,
                *args,
            ],
            repo.main,
            env,
        )

    def current():
        repo.primary()
        require(delivery.clean(repo.main) == head, "主线漂移")
        require(git("remote", "get-url", "--all", "origin") == URL, "公开读取目标不符")
        require(
            git("remote", "get-url", "--push", "--all", "origin") == TARGET
            and git("ls-remote", "--get-url", TARGET) == TARGET,
            "SSH 推送目标不符",
        )
        require(delivery.ancestor(repo.main, base, head), "未确认快进关系")

    def record(action):
        with repo.transaction() as db:
            delivery.event(db, item, actor, action, base + " " + head)

    with ci.serial(repo):
        with repo.transaction() as db:
            item = db.execute(
                "SELECT * FROM deliveries WHERE state='merged' AND id=?", (number,)
            ).fetchone()
            require(
                item
                and item["released_by"] == actor
                and head == item["merged"]
                and base == item["base"],
                "交付、合入版本或原负责人不符",
            )
        record("push-pending")
        try:
            current()
            require(
                delivery.git(repo.main, "show", "-s", "--format=%P", head)
                == item["base"] + " " + item["head"],
                "合入父提交不符",
            )
            if not item["recycled"]:
                with contextlib.redirect_stdout(sys.stderr):
                    ci.finish(repo, actor, number)
            with repo.transaction() as db:
                require(
                    db.execute(
                        "SELECT 1 FROM events WHERE action='cleanup' AND branch=? "
                        "AND actor=? AND detail=?",
                        (item["branch"], actor, item["head"] + " " + head),
                    ).fetchone(),
                    "缺少清理凭据",
                )
            require(
                not os.path.lexists(item["path"])
                and not delivery.git(repo.main, "branch", "--list", item["branch"]),
                "清理未完成",
            )
            current()
            send(git, TARGET, base, head, current, destination="origin")
            require(read_master(git, URL) == head, "HTTPS 回读不一致")
            record("push-confirmed")
        except (Blocked, RuntimeError, sp.SubprocessError, OSError):
            record("push-deferred")
            raise
        refresh_tracking(git, head)


def relay(number, base, head, resume_seconds=300):
    import coord_ci as ci

    require(0 <= resume_seconds <= 900, "恢复窗口须为 0～900 秒")
    deadline = time.monotonic() + resume_seconds
    delay = 1
    while True:
        try:
            sync_once(number, base, head)
            break
        except (
            ci.Waiting,
            Temporary,
            sp.TimeoutExpired,
            BrokenPipeError,
            ConnectionResetError,
        ):
            if not resume_seconds or time.monotonic() + delay >= deadline:
                raise RuntimeError("同步恢复超时，保留待核实记录") from None
            print("同步暂时中断，原范围复核等待秒数", delay, file=sys.stderr, flush=True)
            time.sleep(delay)
            require(time.monotonic() < deadline, "同步恢复超时，保留待核实记录")
            delay = min(15, delay * 2)
    # 双端确认是不可逆的分界，TEST 失败不得重放收尾。
    print("SSH 与 HTTPS 已确认 master", head, flush=True)
    follow_test(head)


def follow_test(head):
    from pathlib import Path

    import coord_delivery as delivery

    require(delivery.clean(Path.cwd()) == head, "GitHub 已确认，TEST 前主线漂移")
    require(
        sp.run([sys.executable, "-B", "scripts/coord_test.py", head], check=False).returncode == 0,
        "GitHub 已确认，TEST 未通过，请查验交付记录",
    )


if __name__ == "__main__":
    from coord_delivery import Blocked

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume-seconds", type=int, default=300)
    parser.add_argument("delivery", type=int)
    parser.add_argument("reviewed_base")
    parser.add_argument("reviewed_head")
    args = parser.parse_args()
    try:
        require(
            args.delivery > 0
            and all(
                re.fullmatch("[a-f0-9]{40}", x) for x in [args.reviewed_base, args.reviewed_head]
            ),
            "要求已审核的完整提交范围",
        )
        relay(args.delivery, args.reviewed_base, args.reviewed_head, args.resume_seconds)
    except (Blocked, RuntimeError, sp.SubprocessError, OSError) as error:
        print(
            str(error) if isinstance(error, (Blocked, RuntimeError)) else "同步中断，请核对现场",
            file=sys.stderr,
        )
        sys.exit(2)
