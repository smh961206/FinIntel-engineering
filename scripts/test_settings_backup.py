"""备份演练使用合成文件，不连接真实数据库或外置盘。"""

import subprocess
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


def test_frozen_backup_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path.resolve()

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(base), *args], text=True
        ).strip()

    git("init", "-b", "master")
    scripts = base / "scripts"
    scripts.mkdir()
    package = base / "data/releases" / ("hs12-backup-" + "a" * 40)
    (package / "scripts").mkdir(parents=True)
    for name in (
        "check_live_recovery",
        "worker_backlog",
        "worker_rollout",
        "runtime_baseline",
    ):
        for path in (base, package):
            (path / f"scripts/{name}.py").write_text("# fixture")
    git("add", "scripts")
    git(
        "-c",
        "user.name=fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-m",
        "fixture",
    )
    state = base / ".finintel-coord"
    state.mkdir()
    marker = state / "home-dev-only"
    marker.write_text(git("rev-parse", "HEAD"))
    marker.chmod(0o600)
    db = state / "state.sqlite3"
    db.touch(mode=0o400)
    monkeypatch.setattr(backup, "root", base)
    monkeypatch.setattr(backup, "package", package)
    monkeypatch.setattr(backup, "retired", True)
    monkeypatch.setattr(backup.g, "inspect_recording", lambda: True)
    with pytest.raises(backup.w.Refused):
        backup.guard()
    git("checkout", "--detach")
    backup.guard()
    monkeypatch.setattr(backup.g, "inspect_recording", lambda: False)
    with pytest.raises(backup.Protected):
        backup.guard()
    db.chmod(0o600)
    with pytest.raises(backup.w.Refused):
        backup.guard()
    db.chmod(0o400)
    (package / "scripts/check_live_recovery.py").write_text("# changed")
    with pytest.raises(backup.w.Refused):
        backup.guard()
    (package / "scripts/check_live_recovery.py").write_text("# fixture")
    marker.write_text("0" * 40)
    with pytest.raises(backup.w.Refused):
        backup.guard()
    marker.unlink()
    marker.symlink_to(db)
    with pytest.raises(backup.w.Refused):
        backup.guard()
