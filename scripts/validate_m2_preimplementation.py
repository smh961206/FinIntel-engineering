"""Validate the review-only M2 contract proposal and its positive/negative samples."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "docs/development/M2-preimplementation"


def main() -> None:
    proposal: dict[str, Any] = yaml.safe_load(
        (PACKAGE / "openapi-proposal.yaml").read_text(encoding="utf-8")
    )
    validate(proposal)

    schemas: dict[str, Any] = proposal["components"]["schemas"]
    samples: list[dict[str, Any]] = json.loads(
        (PACKAGE / "contract-samples.json").read_text(encoding="utf-8")
    )
    checked = 0
    for sample in samples:
        schema_name = sample["schema"]
        assert schema_name in schemas, f"unknown proposal schema: {schema_name}"
        root_schema = {
            "$ref": f"#/components/schemas/{schema_name}",
            "components": {"schemas": schemas},
        }
        errors = list(Draft202012Validator(root_schema).iter_errors(sample["data"]))
        is_valid = not errors
        assert is_valid == sample["valid"], (
            f"{schema_name}: expected valid={sample['valid']}, got {is_valid}: {errors}"
        )
        checked += 1

    print(
        f"PASS: M2 proposal OpenAPI 3.1.1 valid; {checked} positive/negative samples matched"
    )


if __name__ == "__main__":
    main()
