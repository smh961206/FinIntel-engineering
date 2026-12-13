"""Normalize uv's CycloneDX output into a deterministic artifact."""

from __future__ import annotations

import argparse
import hashlib
import json
import uuid
from pathlib import Path
from typing import Any


def normalize_sbom(value: dict[str, Any]) -> dict[str, Any]:
    """Return stable ordering, serial number and metadata for a CycloneDX document."""
    metadata = value.get("metadata")
    if isinstance(metadata, dict):
        metadata.pop("timestamp", None)

    components = value.get("components")
    if isinstance(components, list):
        components.sort(
            key=lambda component: (
                component.get("bom-ref", "") if isinstance(component, dict) else ""
            )
        )

    dependencies = value.get("dependencies")
    if isinstance(dependencies, list):
        for dependency in dependencies:
            if not isinstance(dependency, dict):
                continue
            child_refs = dependency.get("dependsOn")
            if isinstance(child_refs, list):
                child_refs.sort()
        dependencies.sort(
            key=lambda dependency: dependency.get("ref", "") if isinstance(dependency, dict) else ""
        )

    canonical = json.dumps(
        {key: item for key, item in value.items() if key != "serialNumber"},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    serial_number = uuid.uuid5(uuid.NAMESPACE_URL, hashlib.sha256(canonical).hexdigest())
    value["serialNumber"] = f"urn:uuid:{serial_number}"
    return value


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    with args.input.open(encoding="utf-8") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise TypeError(f"{args.input} 不是 CycloneDX JSON 对象")

    normalized = normalize_sbom(value)
    args.output.write_text(
        json.dumps(normalized, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
