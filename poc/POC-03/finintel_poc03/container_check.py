from __future__ import annotations

import argparse
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from . import browser_smoke, offline_runner, reference_audit


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run POC-03 checks inside the isolated container")
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args()


def _run(command: list[str], output: Path, name: str) -> dict[str, object]:
    result = subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    (output / f"{name}.txt").write_text(result.stdout + result.stderr, encoding="utf-8")
    return {
        "command": command,
        "exit_code": result.returncode,
        "evidence": str(output / f"{name}.txt"),
    }


def main() -> int:
    args = parse_args()
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    checks: dict[str, dict[str, object]] = {
        "ruff": _run(
            ["ruff", "check", "--no-cache", "finintel_poc03", "tests"],
            output,
            "ruff",
        ),
        "ruff_format": _run(
            ["ruff", "format", "--check", "--no-cache", "finintel_poc03", "tests"],
            output,
            "ruff-format",
        ),
        "mypy": _run(
            ["mypy", "--cache-dir=/tmp/poc03-mypy-cache", "--no-incremental"],
            output,
            "mypy",
        ),
        "pytest": _run(
            ["pytest", "-q", "-p", "no:cacheprovider"],
            output,
            "pytest",
        ),
    }
    reference = reference_audit.run(
        Path("fixtures/references.yaml"),
        output / "reference-audit.json",
    )
    offline = offline_runner.run(output)
    browser_smoke.main_args(output / "browser-smoke.json")
    runtime = {
        "completed_at": datetime.now(UTC).isoformat(),
        "uid": os.getuid(),
        "gid": os.getgid(),
        "cwd": str(Path.cwd()),
        "checks": checks,
        "reference_audit": reference,
        "offline_contracts": offline,
        "real_platform_access": False,
    }
    (output / "container-summary.json").write_text(
        json.dumps(runtime, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    passed = all(item["exit_code"] == 0 for item in checks.values())
    if not passed:
        for name, item in checks.items():
            if item["exit_code"] == 0:
                continue
            evidence_path = Path(str(item["evidence"]))
            print(f"FAIL {name} exit={item['exit_code']}", flush=True)
            print(evidence_path.read_text(encoding="utf-8")[-8000:], flush=True)
    print("PASS: POC-03 offline container checks" if passed else "FAIL: POC-03 checks")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
