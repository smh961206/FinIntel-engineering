"""只读核验 finintel-demo 的直播处理代码与指定 Git 提交一致。"""

import argparse
import hashlib
import re
import subprocess
from pathlib import Path

from check_live_recovery import PROJECT, docker, target

ROOT = Path(__file__).resolve().parents[1]
# 仅查版本化业务代码，不读取环境、凭据、媒体或日志。
COMMON = ("recording/retirement",)
CLEANUP = COMMON + ("live_media_cleanup",)
CAPTURE = COMMON + (
    "recording/automatic",
    "recording/deferred_archive",
    "recording/reconcile",
    "recording/timeout_tail",
)
PROCESSING = COMMON + (
    "ai/prompt_review",
    "live_health",
    "live_media",
    "live_policy",
    "recording/audio_status",
    "recording/dispatch",
    "recording/recovery",
    "runtime/service",
    "timeline/closeout",
    "timeline/generation",
    "timeline/persistence",
    "timeline/report_index",
    "timeline/schedule",
    "timeline/transcript_final",
    "transcription/persistence",
    "transcription/pilot",
    "transcription/reading_layout_jobs",
    "transcription/real_correction",
    "transcription/schedule",
)
SERVICES = {
    "api": (
        *PROCESSING,
        "history",
        "live_media_cleanup",
        "live_read",
        "ai/prompt_admin",
    ),
    "worker": PROCESSING,
    "batch-worker-1": PROCESSING,
    "batch-worker-2": PROCESSING,
    "collector": CAPTURE,
    "scheduler": CLEANUP,
}


def git(*args: str) -> bytes:
    return subprocess.run(
        ("git", *args), cwd=ROOT, capture_output=True, check=True, timeout=10
    ).stdout


def inventory() -> dict[str, str]:
    rows = docker(
        "ps",
        "--filter",
        f"label=com.docker.compose.project={PROJECT}",
        "--filter",
        "health=healthy",
        "--format",
        '{{.ID}} {{.Label "com.docker.compose.service"}}',
    ).splitlines()
    found: dict[str, str] = {}
    for row in rows:
        identifier, service = row.split()
        if service not in SERVICES:
            continue
        if service in found or not re.fullmatch("[a-f0-9]{12,64}", identifier):
            raise ValueError("目标服务不唯一")
        found[service] = identifier
    if found.keys() != SERVICES.keys():
        raise ValueError("缺少健康的目标服务")
    return found


def mismatches(container: str, expected: dict[str, str]) -> list[str]:
    paths = [f"/app/src/finintel/{module}.py" for module in expected]
    lines = docker("exec", container, "sha256sum", *paths).splitlines()
    if len(lines) != len(paths):
        raise ValueError("容器校验结果不完整")
    result = []
    for module, path, line in zip(expected, paths, lines, strict=True):
        digest, filename = line.split()
        if filename != path or not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("容器核验路径或摘要异常")
        if expected[module] != digest:
            result.append(module)
    return result


def verify(revision: str) -> int:
    if not re.fullmatch(r"HEAD|[a-f0-9]{7,40}", revision):
        raise ValueError("请提供 HEAD 或十六进制提交编号")
    commit = git("rev-parse", "--verify", revision + "^{commit}").decode().strip()
    target()
    before = inventory()
    hashes = {
        name: hashlib.sha256(
            git("show", f"{commit}:backend/src/finintel/{name}.py")
        ).hexdigest()
        for name in set().union(*SERVICES.values())
    }
    failures = 0
    for service, modules in SERVICES.items():
        try:
            wrong = mismatches(before[service], {m: hashes[m] for m in modules})
        except subprocess.CalledProcessError:
            print(service, "容器内缺少源码或无法读取")
            failures += 1
            continue
        failures += bool(wrong)
        print(
            service,
            "版本不一致 " + " ".join(wrong) if wrong else f"{len(modules)} 项一致",
        )
    if inventory() != before:
        raise ValueError("核验期间发生容器替换")
    print("核对提交", commit[:12], "不一致服务数", failures)
    return 1 if failures else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default="HEAD")
    try:
        raise SystemExit(verify(parser.parse_args().revision))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print("无法完整核验直播部署", type(exc).__name__)
        raise SystemExit(2) from None
