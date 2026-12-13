import json
from pathlib import Path

from finintel.supply_chain.pnpm_sbom import build_sbom


def test_pnpm_sbom_uses_lock_versions_hashes_and_direct_edges(tmp_path: Path) -> None:
    lockfile = tmp_path / "pnpm-lock.yaml"
    lockfile.write_text(
        """
lockfileVersion: '9.0'
importers:
  .:
    dependencies:
      react:
        specifier: 19.3.1
        version: 19.3.1
packages:
  react@19.3.1:
    resolution: {integrity: sha512-YQ==}
snapshots:
  react@19.3.1: {}
""".lstrip(),
        encoding="utf-8",
    )
    licenses = tmp_path / "node-licenses.json"
    licenses.write_text(
        json.dumps(
            {
                "MIT": [
                    {
                        "name": "react",
                        "versions": ["19.3.1"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    sbom = build_sbom(lockfile, licenses, "@finintel/web", "0.1.0")

    assert sbom["bomFormat"] == "CycloneDX"
    assert sbom["components"][0]["purl"] == "pkg:npm/react@19.3.1"
    assert sbom["components"][0]["hashes"] == [{"alg": "SHA-512", "content": "61"}]
    assert sbom["dependencies"][-1] == {
        "ref": "@finintel/web@0.1.0",
        "dependsOn": ["pkg:npm/react@19.3.1"],
    }
