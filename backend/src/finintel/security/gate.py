"""Evaluate raw image scans against the approved vulnerability policy."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import yaml

from finintel.security.models import (
    ExceptionDocument,
    GateFinding,
    GateResult,
    ScanManifest,
    SecurityPolicy,
    VexDocument,
    VexStatement,
)


@dataclass(frozen=True)
class Finding:
    image: str
    cve: str
    severity: str
    component: str
    version: str
    fixed_version: str | None
    source_url: str | None


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        value = yaml.safe_load(stream)
    if not isinstance(value, dict):
        raise TypeError(f"{path} 不是 YAML 对象")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_purl(purl: str) -> tuple[str, str]:
    normalized = unquote(purl.partition("?")[0])
    without_scheme = normalized.removeprefix("pkg:")
    package_component = without_scheme.rsplit("/", maxsplit=1)[-1]
    component, separator, version = package_component.rpartition("@")
    if separator == "" or component == "" or version == "":
        raise ValueError(f"无法解析 purl: {purl}")
    return component, version


def _findings(path: Path, image: str) -> tuple[list[Finding], dict[str, int]]:
    with path.open(encoding="utf-8") as stream:
        document = json.load(stream)
    if not isinstance(document, dict):
        raise TypeError(f"{path} 不是 SARIF 对象")

    runs = document.get("runs")
    if not isinstance(runs, list) or len(runs) != 1 or not isinstance(runs[0], dict):
        raise ValueError(f"{path} 必须包含一个 SARIF run")
    rules = runs[0].get("tool", {}).get("driver", {}).get("rules", [])
    results = runs[0].get("results", [])
    if not isinstance(rules, list) or not isinstance(results, list):
        raise TypeError(f"{path} SARIF rules/results 无效")

    normalized: list[Finding] = []
    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0, "unknown": 0}
    for result in results:
        if not isinstance(result, dict):
            continue
        index = result.get("ruleIndex")
        if not isinstance(index, int) or not 0 <= index < len(rules):
            raise ValueError(f"{path} 存在无效 ruleIndex")
        rule = rules[index]
        if not isinstance(rule, dict):
            continue
        properties = rule.get("properties", {})
        if not isinstance(properties, dict):
            properties = {}
        severity = str(properties.get("cvssV3_severity", "")).lower()
        if severity not in counts:
            severity = "unknown"
        counts[severity] += 1
        if severity not in {"critical", "high", "unknown"}:
            continue

        purls = properties.get("purls", [])
        if not isinstance(purls, list) or not purls or not isinstance(purls[0], str):
            raise ValueError(f"{path} {result.get('ruleId')} 缺少组件 purl")
        component, version = _parse_purl(purls[0])
        fixed_raw = properties.get("fixed_version")
        fixed_version = fixed_raw if isinstance(fixed_raw, str) else None
        normalized.append(
            Finding(
                image=image,
                cve=str(result.get("ruleId", "UNKNOWN")),
                severity=severity,
                component=component,
                version=version,
                fixed_version=fixed_version,
                source_url=rule.get("helpUri"),
            )
        )
    return normalized, counts


def _has_fix(fixed_version: str | None) -> bool:
    return bool(fixed_version and fixed_version.strip().lower() != "not fixed")


def _exception_applies(
    policy: SecurityPolicy,
    document: ExceptionDocument,
    finding: Finding,
    image_digest: str,
    architecture: str,
    today: date,
) -> tuple[bool, str]:
    for entry in document.exceptions:
        if (
            entry.cve != finding.cve
            or entry.component != finding.component
            or entry.version != finding.version
            or entry.image_digest != image_digest
            or entry.architecture != architecture
        ):
            continue
        if entry.status != "approved":
            continue
        if (
            entry.approved_by is None
            or entry.approval_role != policy.exceptions.approver_role
            or entry.approved_at is None
            or entry.expires_on is None
        ):
            return False, f"{entry.id} 缺少有效项目负责人批准字段"
        if entry.approved_at.tzinfo is None:
            return False, f"{entry.id} approved_at 必须包含时区"
        if entry.approved_at.date() > today or entry.expires_on < today:
            return False, f"{entry.id} 已过期或尚未生效"
        validity_days = (entry.expires_on - entry.approved_at.date()).days
        if validity_days > policy.exceptions.max_validity_days:
            return False, f"{entry.id} 有效期 {validity_days} 天超过政策"
        return True, f"approved by {entry.approved_by}"
    return False, "无匹配批准例外"


def _load_vex(
    repo_root: Path,
    policy: SecurityPolicy,
) -> tuple[list[VexStatement], list[str]]:
    directory = repo_root / policy.vex.approved_directory
    statements: list[VexStatement] = []
    errors: list[str] = []
    if not directory.exists():
        return statements, [f"VEX 目录不存在: {policy.vex.approved_directory}"]
    for path in sorted((*directory.glob("*.yaml"), *directory.glob("*.yml"))):
        try:
            document = VexDocument.model_validate(_load_yaml(path))
            statements.extend(document.statements)
            for statement in document.statements:
                if statement.justification not in policy.vex.allowed_justifications:
                    errors.append(f"{path.name}: 不允许的 VEX justification")
                if statement.reviewed_at.tzinfo is None or statement.reviewed_by == "":
                    errors.append(f"{path.name}: VEX 缺少时区审核人或时间")
                if not statement.evidence:
                    errors.append(f"{path.name}: VEX 没有证据")
                for evidence in statement.evidence:
                    evidence_path = (repo_root / evidence.path).resolve()
                    if not evidence_path.is_relative_to(repo_root.resolve()):
                        errors.append(f"{path.name}: VEX 证据越界 {evidence.path}")
                    elif not evidence_path.is_file():
                        errors.append(f"{path.name}: VEX 证据不存在 {evidence.path}")
                    elif _sha256(evidence_path) != evidence.sha256:
                        errors.append(f"{path.name}: VEX 证据哈希不匹配 {evidence.path}")
        except (ValueError, TypeError) as error:
            errors.append(f"{path.name}: 无法解析 VEX: {error}")
    return statements, errors


def _vex_applies(
    policy: SecurityPolicy,
    statements: list[VexStatement],
    finding: Finding,
    image_digest: str,
    architecture: str,
) -> bool:
    return any(
        statement.status == "not_affected"
        and statement.justification in policy.vex.allowed_justifications
        and statement.cve == finding.cve
        and statement.component == finding.component
        and statement.version == finding.version
        and statement.image_digest == image_digest
        and statement.architecture == architecture
        and bool(statement.evidence)
        for statement in statements
    )


def _verify_image(tag: str, expected_digest: str, expected_arch: str) -> str | None:
    completed = subprocess.run(
        ["docker", "image", "inspect", tag, "--format", "{{.Id}}|{{.Os}}/{{.Architecture}}"],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if completed.returncode != 0:
        return f"无法检查本地镜像 {tag}: {completed.stderr.strip()}"
    digest, _, architecture = completed.stdout.strip().partition("|")
    if digest != expected_digest or architecture != expected_arch:
        return f"{tag} 当前身份 {digest}/{architecture} 与扫描时不一致"
    return None


def evaluate(
    policy: SecurityPolicy,
    manifest: ScanManifest,
    exceptions: ExceptionDocument,
    repo_root: Path,
    platform: str,
    today: date,
    verify_current_images: bool,
) -> GateResult:
    violations: list[str] = []
    findings: list[GateFinding] = []
    image_counts: dict[str, dict[str, int]] = {}
    approved_used = 0
    vex_used = 0

    if manifest.scanner_version not in policy.scanner.accepted_versions:
        violations.append(f"扫描器版本未审核: {manifest.scanner_version}")
    if manifest.platform != platform:
        violations.append(f"扫描平台 {manifest.platform} 与门禁平台 {platform} 不一致")

    vex_statements, vex_errors = _load_vex(repo_root, policy)
    violations.extend(vex_errors)
    for name, image_policy in policy.images.items():
        record = manifest.images.get(name)
        if record is None:
            violations.append(f"缺少镜像扫描记录: {name}")
            continue
        expected_tag = f"{image_policy.repository}:{platform.replace('/', '-')}"
        if record.tag != expected_tag or record.architecture != platform:
            violations.append(f"{name} 扫描范围与策略不一致")
        report_path = (repo_root / record.report).resolve()
        if not report_path.is_relative_to(repo_root.resolve()) or not report_path.is_file():
            violations.append(f"{name} 扫描报告路径无效")
            continue
        if _sha256(report_path) != record.report_sha256:
            violations.append(f"{name} 扫描报告在记录后被修改")
            continue
        if verify_current_images:
            image_error = _verify_image(record.tag, record.image_digest, record.architecture)
            if image_error is not None:
                violations.append(image_error)

        image_findings, counts = _findings(report_path, name)
        image_counts[name] = counts
        for finding in image_findings:
            if _vex_applies(policy, vex_statements, finding, record.image_digest, platform):
                vex_used += 1
                findings.append(
                    GateFinding(
                        image=name,
                        cve=finding.cve,
                        severity=finding.severity,
                        component=finding.component,
                        version=finding.version,
                        fixed_version=finding.fixed_version,
                        source_url=finding.source_url,
                        disposition="vex_not_affected",
                        reason="已审核 VEX 证明组件不受影响",
                    )
                )
                continue

            if finding.severity == "critical":
                reason = "Critical 默认阻塞，不接受例外"
                violations.append(f"{name}: {finding.cve} Critical")
                disposition = "blocked"
            elif finding.severity == "unknown":
                reason = "未知严重性阻塞"
                violations.append(f"{name}: {finding.cve} 未知严重性")
                disposition = "blocked"
            elif _has_fix(finding.fixed_version):
                reason = f"存在修复版本 {finding.fixed_version}，必须先升级"
                violations.append(f"{name}: {finding.cve} 可修复 High")
                disposition = "blocked"
            else:
                allowed, exception_reason = _exception_applies(
                    policy,
                    exceptions,
                    finding,
                    record.image_digest,
                    platform,
                    today,
                )
                if allowed:
                    approved_used += 1
                    reason = exception_reason
                    disposition = "exception"
                else:
                    reason = exception_reason
                    violations.append(f"{name}: {finding.cve} 无有效风险例外")
                    disposition = "blocked"

            findings.append(
                GateFinding(
                    image=name,
                    cve=finding.cve,
                    severity=finding.severity,
                    component=finding.component,
                    version=finding.version,
                    fixed_version=finding.fixed_version,
                    source_url=finding.source_url,
                    disposition=disposition,
                    reason=reason,
                )
            )

    return GateResult(
        version="1.0",
        platform=platform,
        evaluated_at=datetime.now(UTC),
        passed=not violations,
        image_counts=image_counts,
        findings=tuple(findings),
        violations=tuple(violations),
        proposed_exceptions=sum(entry.status == "proposed" for entry in exceptions.exceptions),
        approved_exceptions_used=approved_used,
        vex_statements_applied=vex_used,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--policy",
        type=Path,
        default=Path("config/security/vulnerability-policy.yaml"),
    )
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--platform")
    parser.add_argument("--skip-image-verification", action="store_true")
    args = parser.parse_args()

    repo_root = args.repo_root.resolve()
    policy_path = args.policy if args.policy.is_absolute() else repo_root / args.policy
    policy = SecurityPolicy.model_validate(_load_yaml(policy_path))
    platform = args.platform or policy.scanner.default_platform
    manifest = ScanManifest.model_validate(
        json.loads((repo_root / policy.scanner.manifest_file).read_text(encoding="utf-8"))
    )
    exception_document = ExceptionDocument.model_validate(
        _load_yaml(repo_root / policy.exceptions.file)
    )
    result = evaluate(
        policy,
        manifest,
        exception_document,
        repo_root,
        platform,
        datetime.now(UTC).date(),
        not args.skip_image_verification,
    )
    result_path = repo_root / policy.result_file
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
    if not result.passed:
        raise SystemExit("SECURITY GATE BLOCKED:\n" + "\n".join(result.violations))
    print(f"PASS: security gate cleared {len(manifest.images)} {platform} images")


if __name__ == "__main__":
    main()
