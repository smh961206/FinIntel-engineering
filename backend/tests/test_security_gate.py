from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import yaml

from finintel.security.gate import evaluate
from finintel.security.models import (
    ExceptionDocument,
    GateResult,
    ScanManifest,
    SecurityPolicy,
    VulnerabilityException,
)

TODAY = date(2026, 12, 13)
IMAGE_DIGEST = "sha256:" + "a" * 64


def _policy() -> SecurityPolicy:
    return SecurityPolicy.model_validate(
        {
            "version": "1.0",
            "scanner": {
                "name": "docker-scout",
                "accepted_versions": ["1.28.0"],
                "format": "sarif",
                "default_platform": "linux/arm64",
                "report_dir": "reports",
                "manifest_file": "reports/scan-manifest.json",
            },
            "images": {"backend": {"repository": "finintel-backend"}},
            "rules": {
                "critical": "block",
                "high_fixed": "block",
                "high_unfixed": "approved_exception",
                "medium": "report",
                "low": "report",
                "unknown": "block",
            },
            "exceptions": {
                "file": "exceptions.yaml",
                "max_validity_days": 30,
                "approver_role": "project_owner",
            },
            "vex": {
                "approved_directory": "vex/approved",
                "allowed_justifications": [
                    "component_not_present",
                    "vulnerable_code_not_in_execute_path",
                ],
            },
            "result_file": "result.json",
        }
    )


def _manifest(repo_root: Path, severity: str, fixed_version: str) -> ScanManifest:
    report = repo_root / "reports" / "backend-linux-arm64.sarif.json"
    report.parent.mkdir(parents=True)
    report.write_text(
        json.dumps(
            {
                "version": "2.1.0",
                "runs": [
                    {
                        "tool": {
                            "driver": {
                                "rules": [
                                    {
                                        "id": "CVE-2026-99999",
                                        "helpUri": "https://example.invalid/CVE-2026-99999",
                                        "properties": {
                                            "cvssV3_severity": severity,
                                            "purls": ["pkg:deb/debian/example@1.2.3"],
                                            "fixed_version": fixed_version,
                                        },
                                    }
                                ]
                            }
                        },
                        "results": [
                            {
                                "ruleId": "CVE-2026-99999",
                                "ruleIndex": 0,
                                "message": {"text": "fixture"},
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    report_hash = hashlib.sha256(report.read_bytes()).hexdigest()
    return ScanManifest.model_validate(
        {
            "version": "1.0",
            "generated_at": "2026-12-13T00:00:00Z",
            "scanner_version": "1.28.0",
            "platform": "linux/arm64",
            "images": {
                "backend": {
                    "tag": "finintel-backend:linux-arm64",
                    "image_digest": IMAGE_DIGEST,
                    "architecture": "linux/arm64",
                    "size_bytes": 1,
                    "report": "reports/backend-linux-arm64.sarif.json",
                    "report_sha256": report_hash,
                }
            },
        }
    )


def _exception(status: str, expires_on: date) -> VulnerabilityException:
    return VulnerabilityException.model_validate(
        {
            "id": "EX-2026-001",
            "status": status,
            "cve": "CVE-2026-99999",
            "component": "example",
            "version": "1.2.3",
            "image_digest": IMAGE_DIGEST,
            "architecture": "linux/arm64",
            "reason": "No fixed release.",
            "impact": "Not reachable in the current runtime.",
            "compensating_control": "Network isolation and non-root user.",
            "approved_by": "responsible-owner",
            "approval_role": "project_owner",
            "approved_at": "2026-12-10T00:00:00Z",
            "expires_on": expires_on.isoformat(),
        }
    )


def _run(
    repo_root: Path,
    severity: str,
    fixed_version: str,
    exceptions: tuple[VulnerabilityException, ...] = (),
) -> GateResult:
    policy = _policy()
    (repo_root / policy.vex.approved_directory).mkdir(parents=True, exist_ok=True)
    return evaluate(
        policy,
        _manifest(repo_root, severity, fixed_version),
        ExceptionDocument(version="1.0", exceptions=exceptions),
        repo_root,
        "linux/arm64",
        TODAY,
        verify_current_images=False,
    )


def test_critical_blocks(tmp_path: Path) -> None:
    result = _run(tmp_path, "critical", "not fixed")
    assert not result.passed


def test_fixed_high_blocks_even_with_exception(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        "high",
        "1.2.4",
        (_exception("approved", TODAY + timedelta(days=7)),),
    )
    assert not result.passed


def test_proposed_exception_does_not_take_effect(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        "high",
        "not fixed",
        (_exception("proposed", TODAY + timedelta(days=7)),),
    )
    assert not result.passed
    assert result.proposed_exceptions == 1


def test_exact_approved_exception_allows_unfixed_high(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        "high",
        "not fixed",
        (_exception("approved", TODAY + timedelta(days=7)),),
    )
    assert result.passed
    assert result.approved_exceptions_used == 1


def test_expired_exception_blocks(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        "high",
        "not fixed",
        (_exception("approved", TODAY - timedelta(days=1)),),
    )
    assert not result.passed


def test_wrong_digest_scope_blocks(tmp_path: Path) -> None:
    exception = _exception("approved", TODAY + timedelta(days=7)).model_copy(
        update={"image_digest": "sha256:" + "b" * 64}
    )
    result = _run(tmp_path, "high", "not fixed", (exception,))
    assert not result.passed


def test_vetted_vex_not_affected_requires_hashed_evidence(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence.txt"
    evidence.write_text("component not present\n", encoding="utf-8")
    evidence_hash = hashlib.sha256(evidence.read_bytes()).hexdigest()
    approved = tmp_path / "vex" / "approved"
    approved.mkdir(parents=True)
    (approved / "backend.yaml").write_text(
        yaml.safe_dump(
            {
                "version": "1.0",
                "statements": [
                    {
                        "cve": "CVE-2026-99999",
                        "component": "example",
                        "version": "1.2.3",
                        "image_digest": IMAGE_DIGEST,
                        "architecture": "linux/arm64",
                        "status": "not_affected",
                        "justification": "vulnerable_code_not_in_execute_path",
                        "reviewed_by": "security-reviewer",
                        "reviewed_at": datetime(2026, 12, 12, tzinfo=UTC).isoformat(),
                        "evidence": [
                            {
                                "path": "evidence.txt",
                                "sha256": evidence_hash,
                                "observation": (
                                    "The executable does not import the vulnerable module."
                                ),
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    result = _run(tmp_path, "high", "not fixed")

    assert result.passed
    assert result.vex_statements_applied == 1


def test_repository_security_configuration_is_valid() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    policy = SecurityPolicy.model_validate(
        yaml.safe_load(
            (repo_root / "config/security/vulnerability-policy.yaml").read_text(encoding="utf-8")
        )
    )
    exceptions = ExceptionDocument.model_validate(
        yaml.safe_load(
            (repo_root / "config/security/vulnerability-exceptions.yaml").read_text(
                encoding="utf-8"
            )
        )
    )

    assert policy.scanner.name == "docker-scout"
    assert exceptions.exceptions == ()
