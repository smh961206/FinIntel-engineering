"""由 check_recording_mounts 启动。仅允许在隔离容器的小型内存盘写入合成文件。"""

import errno
import json
import os
import platform
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from finintel.recording.access import media_directory
from finintel.recording.independent import NAME
from finintel.recording.lease import Video
from finintel.recording.reclaim import _move, _stamps, _target, _Verified
from finintel.recording.replica_probe import _preflight
from finintel.recording.replicas import Kind, Replica, _fingerprint


def _free(path: Path) -> int:
    volume = os.statvfs(path)
    return volume.f_bavail * volume.f_frsize


def exercise(root: Path) -> None:
    media = root / "media"
    scratch = root / "scratch"
    scratch.mkdir()
    shutil.copytree("/bundle", media)
    manifest = json.loads((media / "manifest.json").read_bytes())
    videos = tuple(Video(**row) for row in manifest["videos"])
    assert videos
    assert (media / NAME).stat().st_size > 0
    with media_directory(media) as fd:
        stamps = _stamps(fd, videos)
    paths = [*sorted(media.glob("spool-*.ts")), media / "capture-input.flv"]
    assert len(paths) > 1
    original = {p: _fingerprint(media, p.name) for p in paths}
    # 仅写当前容器的 64 MiB 内存盘。真 ENOSPC 后核对保护，释放压力文件再做计量。
    filler = scratch / "pressure"
    try:
        with filler.open("xb", buffering=0) as stream:
            block = bytes(1024**2)
            for _ in range(66):
                stream.write(block)
    except OSError as error:
        if error.errno != errno.ENOSPC:
            raise
    else:
        raise AssertionError("未遇到硬限额")
    assert _free(root) == 0
    try:
        _preflight(media, scratch, 1)
    except OSError as error:
        if error.errno != errno.ENOSPC:
            raise
    else:
        raise AssertionError("空间不足时不得执行核验")
    assert all(_fingerprint(media, p.name) == original[p] for p in paths)
    assert not list(media.glob(".reclaim-*"))
    filler.unlink()
    print("64 MiB 内存盘已触发 ENOSPC，保留全部合成副本")
    for path in paths:
        kind: Kind = "ts" if path.suffix == ".ts" else "input"
        digest, device, inode, modified, size = original[path]
        replica = Replica(
            path.name, kind, digest, size, 0, videos[-1].end_ms, device, inode, modified
        )
        verified = {media: _Verified({}, kind, {}, videos, stamps)}
        allocated = path.stat().st_blocks * 512
        before = _free(media)
        for remove in (False, True):
            checked = _target(media, replica, remove)
            _move(media, replica, remove, archives=verified, checked=checked)
            if not remove:
                assert _free(media) == before
        released = _free(media) - before
        assert released == allocated
        assert released > 0
        print(kind, path.name, "逻辑字节", size, "实际净释放", released)
    with media_directory(media) as fd:
        assert _stamps(fd, videos) == stamps
    assert all(_fingerprint(media, v.name)[0] == v.digest for v in videos)
    assert not list(media.glob(".reclaim-*"))


if __name__ == "__main__":
    tmp = Path("/tmp")
    if (
        not __debug__
        or platform.system() != "Linux"
        or not tmp.is_mount()
        or " /tmp tmpfs " not in Path("/proc/mounts").read_text()
        or shutil.disk_usage(tmp).total != 64 * 1024**2
        or not os.statvfs("/bundle").f_flag & os.ST_RDONLY
    ):
        raise RuntimeError("仅允许隔离容器内的只读合成输入和独立 64 MiB 内存盘")
    with TemporaryDirectory(dir=tmp) as directory:
        exercise(Path(directory))
