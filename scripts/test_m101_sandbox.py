"""离线检查沙箱探测不会把缺失或异常证据判为成功。"""

import json
from pathlib import Path

import pytest
from m101_sandbox import check

BASE = "Uid: 10001 10001 10001 10001\nNoNewPrivs: 1\nCapEff: 0\nSeccomp: 2\n"
BROWSER = "NSpid: 7\nSeccomp_filters: 1\n"
RENDERER = "NSpid: 9 2 1\nSeccomp_filters: 2\n"
CMD = b"/bin/chrome --type=renderer"


@pytest.fixture
def proc(tmp_path: Path) -> Path:
    for pid, cmd in [("self", b""), ("7", b"/bin/chrome\0--headless"), ("9", CMD)]:
        path = tmp_path / pid
        path.mkdir()
        (path / "status").write_text(BASE + (RENDERER if pid == "9" else BROWSER))
        (path / "cmdline").write_bytes(cmd)
    return tmp_path


def test_sandbox(proc: Path) -> None:
    check(proc)


@pytest.mark.parametrize(
    ("cmd", "status"),
    [
        (b"", BASE + RENDERER),
        (CMD + b" --no-sandbox", BASE + RENDERER),
        (
            b"/bin/chrome\0--type=renderer\0--disable-seccomp-filter-sandbox",
            BASE + RENDERER,
        ),
        (CMD, BASE + RENDERER.replace("9 2 1", "9")),
        (CMD, BASE + RENDERER.replace("filters: 2", "filters: 1")),
        (CMD, BASE.replace("CapEff: 0", "CapEff: 1") + RENDERER),
        (CMD, BASE.replace("NoNewPrivs: 1", "NoNewPrivs: 0") + RENDERER),
    ],
)
def test_reject_missing_isolation(proc: Path, cmd: bytes, status: str) -> None:
    (proc / "9/cmdline").write_bytes(cmd)
    (proc / "9/status").write_text(status)
    with pytest.raises(AssertionError):
        check(proc)


def test_restricted_namespace_rules() -> None:
    policy = Path(__file__).resolve().parents[1] / "deploy/ci/m101-seccomp.json"
    profile = json.loads(policy.read_text())
    assert profile["defaultAction"] == "SCMP_ACT_ERRNO"
    assert profile["architectures"] == ["SCMP_ARCH_AARCH64"]
    restricted = set()
    for rule in profile["syscalls"]:
        if rule["action"] != "SCMP_ACT_ALLOW":
            continue
        names = set(rule["names"])
        assert not names.intersection(
            {"mount", "setns", "ptrace", "bpf", "clone3", "pivot_root"}
        )
        for call in names & {"clone", "unshare"}:
            (arg,) = rule["args"]
            assert arg["index"] == 0
            restricted.add((call, arg["op"], arg["value"], arg.get("valueTwo")))
    assert restricted == {
        ("clone", "SCMP_CMP_MASKED_EQ", 0x7E020000, 0),
        ("clone", "SCMP_CMP_EQ", 0x10000011, None),
        ("clone", "SCMP_CMP_EQ", 0x20000011, None),
        ("clone", "SCMP_CMP_EQ", 0x70000011, None),
        ("unshare", "SCMP_CMP_EQ", 0x10000000, None),
    }


def test_amd64_only_changes_equivalent_calls() -> None:
    directory = Path(__file__).resolve().parents[1] / "deploy/ci"
    expected = json.loads((directory / "m101-seccomp.json").read_text())
    actual = json.loads((directory / "m101-seccomp-amd64.json").read_text())
    expected["architectures"] = ["SCMP_ARCH_X86_64"]
    additions = [
        "access",
        "arch_prctl",
        "chmod",
        "dup2",
        "epoll_wait",
        "getpgrp",
        # publish_manifest 使用双路径 os.link，AMD64 的默认调用与 linkat 分开。
        "link",
        "lstat",
        "mkdir",
        "open",
        "pipe",
        "poll",
        "readlink",
        "rename",
        "rmdir",
        "select",
        "stat",
        "symlink",
        "time",
        "unlink",
    ]
    rule = expected["syscalls"][0]
    rule["names"] = sorted(set(rule["names"] + additions))
    assert actual == expected
