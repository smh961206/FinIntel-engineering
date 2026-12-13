"""Apply the initial dependency license policy to generated inventories."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any

ALLOWED_LICENSES = {
    "Apache Software License",
    "Apache Software License; MIT License",
    "Apache-2.0",
    "Apache-2.0 OR BSD-2-Clause",
    "Apache-2.0 OR BSD-3-Clause",
    "0BSD",
    "(MIT OR CC0-1.0)",
    "BSD License",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "BlueOak-1.0.0",
    "CC-BY-3.0",
    "CC-BY-4.0",
    "CC0-1.0",
    "ISC",
    "LGPL-3.0-only",
    "MIT",
    "MIT-0",
    "MIT AND PSF-2.0",
    "MIT License",
    "MPL-2.0",
    "Mozilla Public License 2.0 (MPL 2.0)",
    "PSF-2.0",
    "Python Software Foundation License",
    "Python-2.0",
}


def _python_violations(path: Path) -> list[str]:
    violations: list[str] = []
    with path.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            name = row.get("Name", "")
            license_name = row.get("License", "")
            if name == "finintel":
                continue
            if license_name not in ALLOWED_LICENSES:
                violations.append(f"Python {name}: {license_name or 'UNKNOWN'}")
    return violations


def _node_violations(path: Path) -> list[str]:
    with path.open(encoding="utf-8") as stream:
        inventory = json.load(stream)
    if not isinstance(inventory, dict):
        raise TypeError(f"{path} 不是许可证 JSON 对象")
    violations: list[str] = []
    for license_name, packages in inventory.items():
        if not isinstance(license_name, str) or not isinstance(packages, list):
            continue
        if license_name in ALLOWED_LICENSES:
            continue
        for package in packages:
            if isinstance(package, dict) and isinstance(package.get("name"), str):
                violations.append(f"Node {package['name']}: {license_name}")
    return violations


def check_license_files(python_licenses: Path, node_licenses: Path) -> list[str]:
    """Return all dependencies outside the approved initial license set."""
    return sorted({*_python_violations(python_licenses), *_node_violations(node_licenses)})


def _load_summary(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise TypeError(f"{path} 不是许可证 JSON 对象")
    return value


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--python-licenses", type=Path, required=True)
    parser.add_argument("--node-licenses", type=Path, required=True)
    args = parser.parse_args()

    violations = check_license_files(args.python_licenses, args.node_licenses)
    if violations:
        raise SystemExit("许可证策略拒绝：\n" + "\n".join(violations))

    node_inventory = _load_summary(args.node_licenses)
    print(f"PASS: 许可证策略允许当前依赖；Node 许可证类型 {len(node_inventory)} 个")


if __name__ == "__main__":
    main()
