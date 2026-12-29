"""备份演练使用合成文件，不连接真实数据库或外置盘。"""

from pathlib import Path

import pytest
import settings_backup as backup


def test_same_volume_and_symlink_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup, "parent", tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path)
    for path in (alias, tmp_path):
        with pytest.raises(ValueError, match="独立私有"):
            backup.disk_target(path, "fixture")


@pytest.mark.parametrize("corrupt", [False, True])
def test_verify_replica_before_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, corrupt: bool
) -> None:
    monkeypatch.setattr(backup, "disk_target", lambda *_: None)
    monkeypatch.setattr(backup, "idle", lambda: None)
    src = tmp_path / "daily-test"
    src.mkdir()
    dst = tmp_path / "external"
    dst.mkdir()
    data = src / "database.dump"
    data.write_bytes(b"fixture")
    proof = {"archive_bytes": 7, "sha256": {data.name: backup.digest(data)}}
    if corrupt:
        data.write_bytes(b"changed")
        with pytest.raises(ValueError, match="校验失败"):
            backup.replicate(src, proof, dst, "fixture")
        assert not (dst / src.name / "manifest.json").exists()
    else:
        receipt = backup.replicate(src, proof, dst, "fixture")
        assert receipt["off_device"] is True
        assert receipt["replica"] == "read_back_verified"
        assert backup.read(dst / src.name / "manifest.json") == receipt


def test_protection_rejects_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        backup.g, "docker", lambda *_, **kwargs: '{"objects":[{"kind":"直播监控"}]}'
    )
    with pytest.raises(backup.Protected):
        backup.idle()
