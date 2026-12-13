"""Generate a deterministic CycloneDX SBOM directly from pnpm-lock.yaml."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

PEER_SUFFIX = re.compile(r"\(.*\)$")


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        value = yaml.safe_load(stream)
    if not isinstance(value, dict):
        raise TypeError(f"{path} 不是 YAML 对象")
    return value


def _split_package_key(key: str) -> tuple[str, str] | None:
    normalized = PEER_SUFFIX.sub("", key)
    separator = normalized.rfind("@")
    if separator <= 0:
        return None
    name = normalized[:separator]
    version = normalized[separator + 1 :]
    if not name or not version:
        return None
    return name, version


def _purl(name: str, version: str) -> str:
    return f"pkg:npm/{quote(name, safe='/')}@{quote(version, safe='')}"


def _hash_from_integrity(integrity: str) -> dict[str, str] | None:
    algorithm, separator, encoded = integrity.partition("-")
    if separator == "":
        return None
    cyclonedx_algorithm = {
        "sha1": "SHA-1",
        "sha256": "SHA-256",
        "sha384": "SHA-384",
        "sha512": "SHA-512",
    }.get(algorithm)
    if cyclonedx_algorithm is None:
        return None
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except ValueError:
        return None
    return {"alg": cyclonedx_algorithm, "content": decoded.hex()}


def _license_index(path: Path) -> dict[tuple[str, str], str]:
    with path.open(encoding="utf-8") as stream:
        raw = json.load(stream)
    if not isinstance(raw, dict):
        raise TypeError(f"{path} 不是许可证 JSON 对象")
    index: dict[tuple[str, str], str] = {}
    for license_name, packages in raw.items():
        if not isinstance(license_name, str) or not isinstance(packages, list):
            continue
        for package in packages:
            if not isinstance(package, dict):
                continue
            name = package.get("name")
            versions = package.get("versions")
            if not isinstance(name, str) or not isinstance(versions, list):
                continue
            for version in versions:
                if isinstance(version, str):
                    index[(name, version)] = license_name
    return index


def _direct_refs(importer: dict[str, Any]) -> set[str]:
    refs: set[str] = set()
    for section in ("dependencies", "devDependencies", "optionalDependencies"):
        dependencies = importer.get(section, {})
        if not isinstance(dependencies, dict):
            continue
        for name, details in dependencies.items():
            if not isinstance(name, str) or not isinstance(details, dict):
                continue
            version = details.get("version")
            if not isinstance(version, str):
                continue
            split = _split_package_key(f"{name}@{version}")
            if split is not None:
                refs.add(_purl(*split))
    return refs


def _snapshot_dependencies(snapshots: dict[str, Any]) -> dict[str, set[str]]:
    dependencies: dict[str, set[str]] = {}
    for snapshot_key, snapshot in snapshots.items():
        if not isinstance(snapshot_key, str) or not isinstance(snapshot, dict):
            continue
        parent = _split_package_key(snapshot_key)
        if parent is None:
            continue
        parent_ref = _purl(*parent)
        child_refs = dependencies.setdefault(parent_ref, set())
        for section in ("dependencies", "optionalDependencies"):
            raw_dependencies = snapshot.get(section, {})
            if not isinstance(raw_dependencies, dict):
                continue
            for name, version in raw_dependencies.items():
                if not isinstance(name, str) or not isinstance(version, str):
                    continue
                child = _split_package_key(f"{name}@{version}")
                if child is not None:
                    child_refs.add(_purl(*child))
    return dependencies


def build_sbom(
    lockfile: Path,
    licenses: Path,
    project_name: str,
    project_version: str,
) -> dict[str, Any]:
    """Build CycloneDX 1.5 from a pnpm v9 lockfile and license inventory."""
    lock = _load_yaml(lockfile)
    packages = lock.get("packages", {})
    snapshots = lock.get("snapshots", {})
    importers = lock.get("importers", {})
    if (
        not isinstance(packages, dict)
        or not isinstance(snapshots, dict)
        or not isinstance(importers, dict)
    ):
        raise TypeError("pnpm 锁文件缺少 packages、snapshots 或 importers")

    license_index = _license_index(licenses)
    components: list[dict[str, Any]] = []
    for package_key, package_metadata in packages.items():
        if not isinstance(package_key, str) or not isinstance(package_metadata, dict):
            continue
        split = _split_package_key(package_key)
        if split is None:
            continue
        name, version = split
        package_ref = _purl(name, version)
        component: dict[str, Any] = {
            "type": "library",
            "bom-ref": package_ref,
            "name": name,
            "version": version,
            "purl": package_ref,
        }
        resolution = package_metadata.get("resolution", {})
        if isinstance(resolution, dict):
            integrity = resolution.get("integrity")
            if isinstance(integrity, str):
                checksum = _hash_from_integrity(integrity)
                if checksum is not None:
                    component["hashes"] = [checksum]
        license_name = license_index.get((name, version))
        if license_name is not None:
            component["licenses"] = [{"license": {"name": license_name}}]
        components.append(component)

    components.sort(key=lambda component: component["bom-ref"])
    snapshot_dependencies = _snapshot_dependencies(snapshots)
    root_ref = f"{project_name}@{project_version}"
    importer = importers.get(".", {})
    if not isinstance(importer, dict):
        importer = {}

    all_refs = {component["bom-ref"] for component in components}
    dependencies = []
    for component in components:
        ref = component["bom-ref"]
        children = sorted(snapshot_dependencies.get(ref, set()) & all_refs)
        dependencies.append({"ref": ref, "dependsOn": children})
    dependencies.append({"ref": root_ref, "dependsOn": sorted(_direct_refs(importer) & all_refs)})

    serial_seed = json.dumps(components, sort_keys=True, separators=(",", ":")).encode()
    serial_number = uuid.uuid5(uuid.NAMESPACE_URL, hashlib.sha256(serial_seed).hexdigest())
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{serial_number}",
        "version": 1,
        "metadata": {
            "tools": [
                {
                    "vendor": "FinIntel",
                    "name": "pnpm_sbom",
                    "version": "1",
                }
            ],
            "component": {
                "type": "application",
                "bom-ref": root_ref,
                "name": project_name,
                "version": project_version,
            },
        },
        "components": components,
        "dependencies": dependencies,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lockfile", type=Path, required=True)
    parser.add_argument("--licenses", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--project-name", default="@finintel/web")
    parser.add_argument("--project-version", default="0.1.0")
    args = parser.parse_args()

    sbom = build_sbom(
        args.lockfile,
        args.licenses,
        args.project_name,
        args.project_version,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(sbom, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
