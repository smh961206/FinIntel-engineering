"""Build complete SARIF reports and a digest-bound scan manifest."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import yaml

from finintel.security.models import ScanManifest, ScannedImage, SecurityPolicy

SCANNER_VERSION = re.compile(r"^version:\s*v?(\d+\.\d+\.\d+)", re.MULTILINE)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_policy(path: Path) -> SecurityPolicy:
    with path.open(encoding="utf-8") as stream:
        raw = yaml.safe_load(stream)
    if not isinstance(raw, dict):
        raise TypeError(f"{path} 不是 YAML 对象")
    return SecurityPolicy.model_validate(raw)


def scanner_version() -> str:
    completed = subprocess.run(
        ["docker", "scout", "version"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    match = SCANNER_VERSION.search(completed.stdout)
    if match is None:
        raise RuntimeError("无法解析 Docker Scout 版本")
    return match.group(1)


def image_identity(tag: str) -> tuple[str, str]:
    completed = subprocess.run(
        ["docker", "image", "inspect", tag, "--format", "{{.Id}}|{{.Os}}/{{.Architecture}}"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    image_digest, separator, architecture = completed.stdout.strip().partition("|")
    if separator == "":
        raise RuntimeError(f"无法解析镜像身份: {tag}")
    return image_digest, architecture


def image_size(tag: str) -> int:
    completed = subprocess.run(
        ["docker", "image", "inspect", tag, "--format", "{{.Size}}"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return int(completed.stdout.strip())


def scan_images(
    policy: SecurityPolicy,
    repo_root: Path,
    platform: str,
) -> ScanManifest:
    """Scan all configured images without severity filters."""
    version = scanner_version()
    if version not in policy.scanner.accepted_versions:
        raise RuntimeError(
            f"Docker Scout {version} 不在已审核版本 {policy.scanner.accepted_versions}"
        )

    report_dir = repo_root / policy.scanner.report_dir
    report_dir.mkdir(parents=True, exist_ok=True)
    records: dict[str, ScannedImage] = {}
    tag_suffix = platform.replace("/", "-")
    for name, image in policy.images.items():
        tag = f"{image.repository}:{tag_suffix}"
        image_digest, architecture = image_identity(tag)
        if architecture != platform:
            raise RuntimeError(f"{tag} 架构为 {architecture}，期望 {platform}")

        report = report_dir / f"{name}-{tag_suffix}.sarif.json"
        temporary = report.with_suffix(f"{report.suffix}.tmp")
        command = [
            "docker",
            "scout",
            "cves",
            "--platform",
            platform,
            "--format",
            "sarif",
            "--output",
            str(temporary),
            f"local://{tag}",
        ]
        try:
            subprocess.run(command, check=True, timeout=900)
            temporary.replace(report)
        finally:
            temporary.unlink(missing_ok=True)

        records[name] = ScannedImage(
            tag=tag,
            image_digest=image_digest,
            architecture=architecture,
            size_bytes=image_size(tag),
            report=str(report.relative_to(repo_root)),
            report_sha256=sha256_file(report),
        )

    return ScanManifest(
        version="1.0",
        generated_at=datetime.now(UTC),
        scanner_version=version,
        platform=platform,
        images=records,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--policy",
        type=Path,
        default=Path("config/security/vulnerability-policy.yaml"),
    )
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--platform", default=os.environ.get("FININTEL_SCAN_PLATFORM"))
    args = parser.parse_args()

    repo_root = args.repo_root.resolve()
    policy_path = args.policy if args.policy.is_absolute() else repo_root / args.policy
    policy = load_policy(policy_path)
    platform = args.platform or policy.scanner.default_platform
    manifest = scan_images(policy, repo_root, platform)
    manifest_path = repo_root / policy.scanner.manifest_file
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        manifest.model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"PASS: scanned {len(manifest.images)} images with Docker Scout "
        f"{manifest.scanner_version} for {platform}"
    )


if __name__ == "__main__":
    main()
