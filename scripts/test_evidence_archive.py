"""用合成数据检查归档权限、校验和与恢复边界。"""

import hashlib
import zipfile
from pathlib import Path

import pytest
from evidence_archive import private_dir, verify


def fixture(directory: Path, name: str, data: bytes = b"sample") -> Path:
    path = directory / "sample.zip"
    with zipfile.ZipFile(path, "w") as stream:
        stream.writestr(name, data)
    path.with_suffix(".sha256").write_text(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n"
    )
    return path


def test_private_permissions_and_fresh_destination(tmp_path: Path) -> None:
    out = tmp_path / "private"
    private_dir(out)
    assert out.stat().st_mode & 0o077 == 0
    out.chmod(0o755)
    with pytest.raises(ValueError, match="私有"):
        private_dir(out)
    archive = fixture(tmp_path, "docs/history/example.md")
    restored = tmp_path / "restored"
    verify(archive, restored)
    assert (restored / "docs/history/example.md").read_bytes() == b"sample"
    with pytest.raises(FileExistsError):
        verify(archive, restored)


@pytest.mark.parametrize(
    "name", ["/tmp/a", "docs/history/../../a", "data/a", "docs/history/a/../b"]
)
def test_reject_outside_sources(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="越界"):
        verify(fixture(tmp_path, name), tmp_path / "restored")
    assert not (tmp_path / "restored").exists()


def test_corruption_fails_before_restore(tmp_path: Path) -> None:
    archive = fixture(tmp_path, "docs/history/example.md")
    archive.with_suffix(".sha256").write_text("0" * 64 + "  docs/history/example.md\n")
    with pytest.raises(ValueError, match="校验失败"):
        verify(archive, tmp_path / "restore")
    assert not (tmp_path / "restore").exists()
