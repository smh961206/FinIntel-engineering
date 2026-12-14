import json
from pathlib import Path

from finintel.supply_chain.normalize_node_licenses import normalize_licenses


def test_normalize_node_licenses_adds_optional_platform_package(tmp_path: Path) -> None:
    lockfile = tmp_path / "pnpm-lock.yaml"
    lockfile.write_text(
        """
packages:
  react@19.3.1:
    resolution: {integrity: sha512-YQ==}
  '@rolldown/binding-linux-x64-gnu@1.4.0':
    resolution: {integrity: sha512-YQ==}
  '@tailwindcss/oxide-linux-x64-gnu@4.3.5':
    resolution: {integrity: sha512-YQ==}
""".lstrip(),
        encoding="utf-8",
    )
    raw_licenses = tmp_path / "licenses.json"
    raw_licenses.write_text(
        json.dumps(
            {
                "MIT": [
                    {
                        "name": "react",
                        "versions": ["19.3.1"],
                        "paths": ["/machine-specific/path"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    inventory = normalize_licenses(lockfile, raw_licenses)

    assert [package["name"] for package in inventory["MIT"]] == [
        "@rolldown/binding-linux-x64-gnu",
        "@tailwindcss/oxide-linux-x64-gnu",
        "react",
    ]
    assert inventory["MIT"][0] == {
        "name": "@rolldown/binding-linux-x64-gnu",
        "versions": ["1.4.0"],
        "license": "MIT",
    }
    assert inventory["MIT"][1] == {
        "name": "@tailwindcss/oxide-linux-x64-gnu",
        "versions": ["4.3.5"],
        "license": "MIT",
    }
    assert "paths" not in inventory["MIT"][2]
