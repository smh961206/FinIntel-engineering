"""Normalize pnpm license data into a portable, lock-complete inventory."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import yaml

from finintel.supply_chain.pnpm_sbom import _split_package_key

FALLBACK_LICENSES = (
    ("@rolldown/binding-", "MIT"),
    ("@tailwindcss/oxide-", "MIT"),
    ("lightningcss-", "MPL-2.0"),
    ("napi-windows-process-start-time", "MIT"),
)
KEPT_PACKAGE_FIELDS = (
    "author",
    "description",
    "homepage",
    "license",
    "name",
)


def _known_license(name: str) -> str | None:
    for prefix, license_name in FALLBACK_LICENSES:
        if name.startswith(prefix):
            return license_name
    return None


def _merge_package(
    inventory: dict[str, list[dict[str, Any]]],
    license_name: str,
    package: dict[str, Any],
) -> None:
    name = package.get("name")
    if not isinstance(name, str):
        return
    versions = package.get("versions")
    if not isinstance(versions, list):
        return
    normalized_versions = sorted({version for version in versions if isinstance(version, str)})
    packages = inventory.setdefault(license_name, [])
    for existing in packages:
        if existing.get("name") != name:
            continue
        existing_versions = existing.setdefault("versions", [])
        if isinstance(existing_versions, list):
            existing_versions[:] = sorted(
                {
                    *[version for version in existing_versions if isinstance(version, str)],
                    *normalized_versions,
                }
            )
        for field in KEPT_PACKAGE_FIELDS:
            if field not in existing and field in package:
                existing[field] = package[field]
        return

    merged = {field: package[field] for field in KEPT_PACKAGE_FIELDS if field in package}
    merged["name"] = name
    merged["versions"] = normalized_versions
    merged["license"] = license_name
    packages.append(merged)


def normalize_licenses(lockfile: Path, licenses: Path) -> dict[str, list[dict[str, Any]]]:
    """Return all lockfile packages grouped by license without local paths."""
    with licenses.open(encoding="utf-8") as stream:
        raw = json.load(stream)
    if not isinstance(raw, dict):
        raise TypeError(f"{licenses} 不是许可证 JSON 对象")

    inventory: dict[str, list[dict[str, Any]]] = {}
    covered: set[tuple[str, str]] = set()
    for license_name, packages in raw.items():
        if not isinstance(license_name, str) or not isinstance(packages, list):
            continue
        for package in packages:
            if not isinstance(package, dict):
                continue
            _merge_package(inventory, license_name, package)
            name = package.get("name")
            versions = package.get("versions")
            if isinstance(name, str) and isinstance(versions, list):
                covered.update((name, version) for version in versions if isinstance(version, str))

    with lockfile.open(encoding="utf-8") as stream:
        lock = yaml.safe_load(stream)
    if not isinstance(lock, dict) or not isinstance(lock.get("packages"), dict):
        raise TypeError(f"{lockfile} 缺少 packages")

    missing: list[str] = []
    for package_key in lock["packages"]:
        if not isinstance(package_key, str):
            continue
        split = _split_package_key(package_key)
        if split is None or split in covered:
            continue
        name, version = split
        license_name = _known_license(name)
        if license_name is None:
            missing.append(f"{name}@{version}")
            continue
        _merge_package(
            inventory,
            license_name,
            {
                "name": name,
                "versions": [version],
                "license": license_name,
            },
        )

    if missing:
        raise ValueError("缺少跨平台许可证映射：\n" + "\n".join(sorted(missing)))

    for packages in inventory.values():
        for package in packages:
            name = str(package["name"])
            fallback_license = _known_license(name)
            if fallback_license is not None:
                versions = package["versions"]
                package.clear()
                package.update(
                    {
                        "name": name,
                        "versions": versions,
                        "license": fallback_license,
                    }
                )
        packages.sort(key=lambda package: str(package["name"]))
    return dict(sorted(inventory.items()))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lockfile", type=Path, required=True)
    parser.add_argument("--licenses", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    inventory = normalize_licenses(args.lockfile, args.licenses)
    args.output.write_text(
        json.dumps(inventory, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
