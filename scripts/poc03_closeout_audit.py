#!/usr/bin/env python3
"""Validate POC-03 final status, acceptance mapping and evidence manifests."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
POC_EVIDENCE = ROOT / "docs/development/poc/POC-03/evidence"

FINAL_EVIDENCE: dict[str, tuple[str, ...]] = {
    "CAP-01": (
        "docs/development/poc/POC-03/cap-01-auth-validation.md",
        "docs/development/poc/POC-03/evidence/cap01-real-run-20261214-1159",
        "docs/development/poc/POC-03/evidence/session-reuse-v1",
    ),
    "CAP-02": (
        "docs/development/poc/POC-03/evidence/cap02-uid-status-live-real-run-20261214-1508",
        "docs/development/poc/POC-03/evidence/cap02-live-monitor-v1",
        "docs/development/poc/POC-03/evidence/cap02-monitor-bilibili-real-20261214-1621",
        "docs/development/poc/POC-03/evidence/cap02-monitor-douyin-real-20261214-1650",
    ),
    "CAP-07": (
        "docs/development/poc/POC-03/evidence/cap07-real-run-20261214-1217",
        "docs/development/poc/POC-03/evidence/adr-028-v1",
    ),
    "CAP-11": (
        "docs/development/poc/POC-03/cap-11-security-validation.md",
        "docs/development/poc/POC-03/evidence/cap11-security-v3",
        "docs/development/poc/POC-03/evidence/cap11-amd64-v1",
        "docs/development/poc/POC-03/evidence/target-environment-v1",
        "docs/development/poc/POC-03/evidence/cap11-real-browser-v1",
    ),
    "AT-018": (
        "docs/development/poc/POC-03/at-018-permission-denied-validation.md",
        "docs/development/poc/POC-03/evidence/at018-permission-denied-v1",
    ),
}


def load_yaml(relative_path: str) -> dict[str, Any]:
    with (ROOT / relative_path).open(encoding="utf-8") as handle:
        loaded = yaml.safe_load(handle)
    if not isinstance(loaded, dict):
        raise TypeError(f"{relative_path} must contain a YAML mapping")
    return loaded


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_manifest(directory: Path, *, root_level_only: bool = False) -> None:
    manifest = directory / "MANIFEST.sha256"
    if not manifest.is_file():
        raise AssertionError(f"missing manifest: {manifest.relative_to(ROOT)}")

    listed: set[Path] = set()
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        expected, separator, raw_path = line.partition("  ")
        if not separator:
            raise AssertionError(f"invalid manifest line: {manifest}: {line}")
        target = (directory / raw_path.removeprefix("./")).resolve()
        if directory.resolve() not in target.parents:
            raise AssertionError(f"manifest path escapes directory: {line}")
        if not target.is_file():
            raise AssertionError(f"manifest target missing: {target.relative_to(ROOT)}")
        if sha256(target) != expected:
            raise AssertionError(f"manifest hash mismatch: {target.relative_to(ROOT)}")
        listed.add(target)

    if root_level_only:
        actual = {
            path.resolve()
            for path in directory.iterdir()
            if path.is_file() and path.name != "MANIFEST.sha256"
        }
    else:
        actual = {
            path.resolve()
            for path in directory.rglob("*")
            if path.is_file() and path.name != "MANIFEST.sha256"
        }
    if listed != actual:
        missing = sorted(str(path.relative_to(ROOT)) for path in actual - listed)
        stale = sorted(str(path.relative_to(ROOT)) for path in listed - actual)
        raise AssertionError(
            f"manifest coverage mismatch: missing={missing}, stale={stale}"
        )


def main() -> None:
    backlog = load_yaml("docs/development/backlog.yaml")
    progress = load_yaml("docs/development/progress.yaml")
    tasks = backlog.get("tasks", backlog)
    if not isinstance(tasks, list):
        raise TypeError("backlog tasks must be a list")
    backlog_poc = next(item for item in tasks if item.get("id") == "POC-03")
    progress_poc = progress["tasks"]["POC-03"]

    assert backlog_poc["status"] == "passed"
    assert progress_poc["status"] == "passed"
    assert set(backlog_poc["acceptance"]) == set(FINAL_EVIDENCE)
    assert all(
        str(value).startswith("pass") for value in progress_poc["acceptance"].values()
    )

    progress_mapping = {
        acceptance_id: tuple(path.rstrip("/") for path in paths)
        for acceptance_id, paths in progress_poc["final_acceptance_evidence"].items()
    }
    assert progress_mapping == FINAL_EVIDENCE

    evidence_entries = progress_poc["evidence"]
    missing = [item for item in evidence_entries if not (ROOT / item).exists()]
    assert not missing, f"missing progress evidence paths: {missing}"

    final_manifest_count = 0
    for acceptance_id, paths in FINAL_EVIDENCE.items():
        for relative_path in paths:
            target = ROOT / relative_path
            assert target.exists(), f"{acceptance_id} evidence missing: {relative_path}"
            if target.is_dir():
                verify_manifest(target)
                final_manifest_count += 1

    verify_manifest(POC_EVIDENCE, root_level_only=True)

    matrix = (ROOT / "docs/development/poc-matrix.md").read_text(encoding="utf-8")
    for acceptance_id in FINAL_EVIDENCE:
        if acceptance_id == "AT-018":
            continue
        row = next(
            line
            for line in matrix.splitlines()
            if line.startswith(f"| {acceptance_id} |")
        )
        assert "| PASS" in row, f"{acceptance_id} is not PASS in poc-matrix.md"

    traceability = (ROOT / "docs/development/traceability.md").read_text(
        encoding="utf-8"
    )
    assert "POC 公开目标范围通过" in traceability

    report = (ROOT / "docs/development/poc/POC-03/report.md").read_text(
        encoding="utf-8"
    )
    assert "POC-03 最终收口审计" in report
    assert "**PASSED（已声明范围）**" in report
    evidence_index = (POC_EVIDENCE / "README.md").read_text(encoding="utf-8")
    for acceptance_id, paths in FINAL_EVIDENCE.items():
        report_row = next(
            line
            for line in report.splitlines()
            if line.startswith(f"| {acceptance_id} |")
        )
        index_row = next(
            line
            for line in evidence_index.splitlines()
            if line.startswith(f"| {acceptance_id} |")
        )
        assert "PASS" in report_row
        for relative_path in paths:
            name = Path(relative_path).name
            assert name in report_row, f"{acceptance_id} report missing {name}"
            assert name in index_row, f"{acceptance_id} evidence index missing {name}"

    print(
        "PASS: POC-03 status=passed; acceptance=5/5; "
        f"evidence_entries={len(evidence_entries)}; "
        f"final_evidence_manifests={final_manifest_count}; root_manifest=verified"
    )


if __name__ == "__main__":
    main()
