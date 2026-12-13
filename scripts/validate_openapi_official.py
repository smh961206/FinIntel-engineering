"""Validate the formal OpenAPI document with an independent OAS 3.1 validator."""

from importlib.metadata import version
from pathlib import Path

import yaml
from openapi_spec_validator import validate

ROOT = Path(__file__).resolve().parents[1]
OPENAPI = ROOT / "openapi.yaml"


def main() -> None:
    document = yaml.safe_load(OPENAPI.read_text(encoding="utf-8"))
    if document.get("openapi") != "3.1.1":
        raise AssertionError("openapi.yaml must declare OpenAPI 3.1.1")
    validate(document, base_uri=OPENAPI.as_uri())
    print(
        "PASS: openapi-spec-validator "
        f"{version('openapi-spec-validator')} accepted OpenAPI {document['openapi']} "
        f"({len(document['paths'])} paths, "
        f"{len(document['components']['schemas'])} schemas)"
    )


if __name__ == "__main__":
    main()
