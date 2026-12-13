import json

from finintel.supply_chain.normalize_python_sbom import normalize_sbom


def test_python_sbom_normalization_is_deterministic() -> None:
    document = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": "urn:uuid:00000000-0000-0000-0000-000000000000",
        "version": 1,
        "metadata": {"timestamp": "2026-12-13T00:00:00Z"},
        "components": [
            {"type": "library", "bom-ref": "z", "name": "z", "version": "1"},
            {"type": "library", "bom-ref": "a", "name": "a", "version": "1"},
        ],
        "dependencies": [
            {"ref": "z", "dependsOn": ["b", "a"]},
            {"ref": "a", "dependsOn": []},
        ],
    }

    first = normalize_sbom(document)
    first_serial = first["serialNumber"]
    second = normalize_sbom(json.loads(json.dumps(first)))

    assert "timestamp" not in first["metadata"]
    assert [component["bom-ref"] for component in first["components"]] == ["a", "z"]
    assert first["dependencies"][0] == {"ref": "a", "dependsOn": []}
    assert first["dependencies"][1] == {"ref": "z", "dependsOn": ["a", "b"]}
    assert second["serialNumber"] == first_serial
