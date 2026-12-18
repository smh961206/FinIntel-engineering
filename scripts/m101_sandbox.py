"""在临时 Collector 内检查实际浏览器进程。只输出隔离指标，不输出命令行。"""

from pathlib import Path


def status(proc: Path) -> dict[str, str]:
    return dict(line.split(":", 1) for line in (proc / "status").read_text().splitlines())


def check(root: Path = Path("/proc"), *, expected_browsers: int = 1) -> None:
    if not __debug__:
        raise RuntimeError("沙箱验收禁止关闭断言")
    baseline = status(root / "self")
    filters = int(baseline["Seccomp_filters"])
    depth = len(baseline["NSpid"].split())
    assert baseline["Uid"].split()[1] == "10001"
    assert filters > 0
    renderers = 0
    browsers = 0
    for proc in root.glob("[0-9]*"):
        try:
            # Chromium 会把渲染进程标题改成用空格分隔的单个 argv。
            args = (proc / "cmdline").read_bytes().replace(b"\0", b" ").split()
            if not args or not args[0].endswith(b"/chrome"):
                continue
            info = status(proc)
        except (FileNotFoundError, ProcessLookupError):
            continue
        renderer = b"--type=renderer" in args
        if not renderer and any(arg.startswith(b"--type=") for arg in args):
            continue
        assert not {
            b"--no-sandbox",
            b"--disable-seccomp-filter-sandbox",
            b"--disable-namespace-sandbox",
        } & {arg.split(b"=")[0] for arg in args}
        assert int(info["NoNewPrivs"]) == 1
        assert int(info["CapEff"], 16) == 0
        assert int(info["Seccomp"]) == 2
        if renderer:
            assert len(info["NSpid"].split()) > depth
            assert int(info["Seccomp_filters"]) > filters
            renderers += 1
        else:
            browsers += 1
    assert expected_browsers in (1, 2)
    assert browsers == expected_browsers, browsers
    assert renderers >= expected_browsers, renderers
    print(
        f"通过：浏览器 {browsers}，渲染进程 {renderers}，嵌套 PID、额外过滤器、禁提权及零有效权限"
    )


if __name__ == "__main__":
    check()
