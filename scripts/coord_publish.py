"""在 Mac 用已核验本地脚本收尾。home-dev 持锁并只输出指定范围的 Git 对象。"""

from __future__ import annotations

import argparse
import os
import re
import subprocess as sp
import sys
import tempfile

URL = "https://github.com/smh961206/FinIntel-engineering.git"
TARGET = "git@github.com:smh961206/FinIntel-engineering.git"
REF = "refs/heads/master"
SSH = [
    "-o",
    "BatchMode=yes",
    "-o",
    "PasswordAuthentication=no",
    "-o",
    "KbdInteractiveAuthentication=no",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "UpdateHostKeys=no",
    "-o",
    "ConnectTimeout=10",
    "-o",
    "ClearAllForwardings=yes",
    "-o",
    "ForwardAgent=no",
    "-o",
    "ControlMaster=no",
    "-o",
    "ControlPath=none",
]


def require(valid, reason):
    if not valid:
        raise RuntimeError(reason)


def run(command, cwd, env, payload=None):
    result = sp.run(
        command,
        cwd=cwd,
        env=env,
        input=payload,
        capture_output=True,
        timeout=120,
        check=False,
    )
    require(result.returncode == 0, "Git 命令失败，请核对身份及远端状态")
    return result.stdout.decode().strip()


def read_master(git, url):
    remote = git("ls-remote", "--refs", "--exit-code", url, REF).split()
    require(
        len(remote) == 2 and remote[1] == REF and re.fullmatch("[0-9a-f]{40}", remote[0]),
        "无法核对远端 master",
    )
    return remote[0]


def fetch_base(git, url, base):
    # 并行分支可能从更早的公开提交分出，完整导入指定基线的可达历史。
    git("fetch", "--no-tags", url, base)
    require(git("rev-parse", "FETCH_HEAD") == base, "基线不一致")


def send(git, url, base, head, confirm):
    git("merge-base", "--is-ancestor", base, head)
    git("fsck", "--connectivity-only", "--no-dangling", head)
    actual = read_master(git, url)
    require(actual in (base, head), "审查后远端已更新")
    confirm()
    if actual != head:
        git("push", "--no-follow-tags", "--recurse-submodules=no", url, head + ":" + REF)
    require(read_master(git, url) == head, "推送后回读不一致")


def source(number, base, head):
    import contextlib

    import coord
    import coord_ci as ci
    import coord_delivery as delivery
    from coord_delivery import Blocked

    actor = coord.owner()
    repo = coord.Registry()
    repo.primary()
    require(ci.enabled(repo), "仅限已交接主线")

    def current():
        repo.primary()
        require(delivery.clean(repo.main) == head, "主线漂移")
        require(
            all(
                delivery.git(repo.main, "remote", "get-url", *flags, "--all", "origin") == URL
                for flags in [(), ("--push",)]
            ),
            "目标不符",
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
                item and item["released_by"] == actor and head == item["merged"],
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
            objects = sp.check_output(
                [
                    "git",
                    "--no-replace-objects",
                    "rev-list",
                    "--objects",
                    "--no-object-names",
                    base + ".." + head,
                ]
            )
            pack = sp.check_output(
                ["git", "--no-replace-objects", "pack-objects", "--stdout"], input=objects
            )
            sys.stdout.buffer.write(str(len(pack)).encode() + b"\n" + pack)
            sys.stdout.buffer.flush()
            require(sys.stdin.readline().strip() == "confirm", "未完成对象校验")
            current()
            print("ready", flush=True)
            require(sys.stdin.readline().strip() == head, "未收到远端回执")
            env = {
                **os.environ,
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_ASKPASS": "/bin/false",
                "GCM_INTERACTIVE": "never",
            }

            def git(*args):
                return run(["git", "-c", "http.followRedirects=false", *args], repo.main, env)

            require(read_master(git, URL) == head, "home-dev 回读不一致")
            record("push-confirmed")
            print("confirmed", flush=True)
        except (Blocked, RuntimeError, sp.SubprocessError, OSError) as exc:
            record("push-deferred")
            raise RuntimeError("收尾未核实，保留主线并检查 history") from exc


def relay(number, base, head):
    owner = os.environ.get("CODEX_THREAD_ID", "")
    require(re.fullmatch("[a-zA-Z0-9_.:-]{1,128}", owner), "缺少负责人")
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": os.environ["HOME"],
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/usr/bin/false",
        "SSH_ASKPASS": "/usr/bin/false",
        "GIT_SSH_COMMAND": "/usr/bin/ssh -F /dev/null -o UseKeychain=no " + " ".join(SSH),
    }
    if "SSH_AUTH_SOCK" in os.environ:
        env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
    with tempfile.TemporaryDirectory(prefix="fi-reviewed-") as bare:

        def git(*args):
            return run(["git", *args], bare, env)

        git("init", "--bare", "--initial-branch=master")
        require(read_master(git, TARGET) in (base, head), "目标版本已变化")
        fetch_base(git, TARGET, base)
        cmd = (
            'cd ~/src/FinIntel-engineering && test "$(git rev-parse HEAD)" = '
            + head
            + " && git diff --quiet HEAD -- scripts && CODEX_THREAD_ID="
            + owner
            + " backend/.venv/bin/python -B scripts/coord_publish.py --source "
            + str(number)
            + " "
            + base
            + " "
            + head
        )
        with sp.Popen(
            ["ssh", *SSH, "home-dev", cmd], stdin=sp.PIPE, stdout=sp.PIPE, env=env
        ) as proc:
            try:
                raw = proc.stdout.readline(24)
                require(raw.strip().isdigit(), "未获得清理和交付凭据")
                size = int(raw)
                require(0 < size <= 256 * 1024 * 1024, "对象包大小异常")
                data = proc.stdout.read(size)
                require(len(data) == size and data.startswith(b"PACK"), "对象包不完整")
                run(["git", "index-pack", "--stdin"], bare, env, data)

                def confirm():
                    proc.stdin.write(b"confirm\n")
                    proc.stdin.flush()
                    require(proc.stdout.readline().strip() == b"ready", "主线复核失败")

                send(git, TARGET, base, head, confirm)
                proc.stdin.write((head + "\n").encode())
                proc.stdin.flush()
                require(
                    proc.stdout.readline().strip() == b"confirmed" and proc.wait(timeout=15) == 0,
                    "源端尚未核实",
                )
            finally:
                proc.stdin.close()
        print("双端确认 master", head, flush=True)
        follow = (
            'cd ~/src/FinIntel-engineering && test "$(git rev-parse HEAD)" = '
            + head
            + " && git diff --quiet HEAD -- scripts && CODEX_THREAD_ID="
            + owner
            + " backend/.venv/bin/python -B scripts/coord_test.py "
            + head
        )
        require(
            sp.run(["ssh", *SSH, "home-dev", follow], env=env, check=False).returncode == 0,
            "GitHub 已确认，TEST 未通过，请查验交付记录",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="store_true", help=argparse.SUPPRESS)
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
        (source if args.source else relay)(args.delivery, args.reviewed_base, args.reviewed_head)
    except (RuntimeError, sp.SubprocessError, OSError) as error:
        print(
            str(error) if isinstance(error, RuntimeError) else "同步中断，请核对现场",
            file=sys.stderr,
        )
        sys.exit(2)
