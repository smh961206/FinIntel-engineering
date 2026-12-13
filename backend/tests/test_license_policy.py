from pathlib import Path

from finintel.supply_chain.check_licenses import check_license_files


def test_license_policy_rejects_third_party_unknown(tmp_path: Path) -> None:
    python_licenses = tmp_path / "python.csv"
    python_licenses.write_text(
        '"Name","Version","License","URL"\n"example","1.0","UNKNOWN","https://example.invalid"\n',
        encoding="utf-8",
    )
    node_licenses = tmp_path / "node.json"
    node_licenses.write_text('{"MIT": [{"name": "allowed"}]}', encoding="utf-8")

    assert check_license_files(python_licenses, node_licenses) == ["Python example: UNKNOWN"]


def test_license_policy_allows_mit0_and_apache_bsd_dual(tmp_path: Path) -> None:
    python_licenses = tmp_path / "python.csv"
    python_licenses.write_text(
        '"Name","Version","License","URL"\n'
        '"cffi","2.1.1","MIT-0","https://example.invalid"\n'
        '"cryptography","50.0.2","Apache-2.0 OR BSD-3-Clause","https://example.invalid"\n',
        encoding="utf-8",
    )
    node_licenses = tmp_path / "node.json"
    node_licenses.write_text("{}", encoding="utf-8")

    assert check_license_files(python_licenses, node_licenses) == []
