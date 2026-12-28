"""M1-05 只读演练。封装信息与 MKV 可单独移交给没有原始输入的重建进程。"""

import hashlib
import json
import shutil
import zlib
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from typing import Any

from finintel.db.models import RecordingRun

from .cleanup_preview import _verification_blocks
from .dispatch import _sealed_bytes
from .equivalence import _materialize, _parts
from .input_journal import INPUT_NAME, InputEvidence
from .lease import Video
from .native_replay import _check_segments, _extract, _normalize, _segment, _transfer
from .replicas import _fingerprint

NAME = "envelope.v1"
_MAGIC = b"FI-FLV\x01"
_MAX_INDEX = 4 * 1024**2
_MAX_DATA = 32 * 1024**2
_MAX_INPUT = 1024**3


@dataclass(frozen=True)
class Seal:
    # 来自打包端的独立凭据，禁止从待重建目录自签。
    run: str
    session: str
    fence: int
    manifest: str
    digest: str


def _blank(folder: Path) -> None:
    if folder.resolve(strict=True) != folder or any(folder.iterdir()):
        raise ValueError("仅允许使用独立空目录")


def _part_hashes(folder: Path, proof: InputEvidence) -> list[str]:
    return [_fingerprint(folder, p.name)[0] for p in proof.paths(folder)]


def prepare(folder: Path, run: RecordingRun, bundle: Path) -> Seal:
    """打包端读取封存证据。临时合卷不会进入交付目录。"""
    _blank(bundle)
    if run.state != "STOPPED" or _verification_blocks(run):
        raise ValueError("封存证据不完整")
    manifest, videos, _ = _parts(folder, run)
    if manifest.get("media_gaps") != [] or manifest.get("media_gap_validation") != "VERIFIED":
        raise ValueError("缺少双轨连续证据")
    with TemporaryDirectory(dir=bundle) as tmp:
        proof, source = _materialize(folder, run, manifest, Path(tmp), limit=_MAX_INPUT)
        if proof.name != INPUT_NAME or proof.media_format != "flv":
            raise ValueError("仅支持完整 FLV 分卷")
        if (
            shutil.disk_usage(bundle).free
            < 5 * 1024**3 + sum(v.size for v in videos) + 5 * proof.size
        ):
            raise ValueError("独立重建空间不足")
        headers = BytesIO()
        with source.open("rb") as data:
            _transfer(data, headers)
    index = {
        key: manifest[key]
        for key in (
            "run",
            "session",
            "fence",
            "videos",
            "segments",
            "spool_sha256",
            "input_capture",
        )
    }
    index["manifest"] = run.process_info["manifest_sha256"]
    index["parts"] = _part_hashes(folder, proof)
    raw = json.dumps(index, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > _MAX_INDEX:
        raise ValueError("独立索引超限")
    blob = _MAGIC + zlib.compress(len(raw).to_bytes(4) + raw + headers.getvalue())
    if len(blob) > _MAX_DATA:
        raise ValueError("封装文件超限")
    for v in videos:
        with (folder / v.name).open("rb") as src, (bundle / v.name).open("xb") as dst:
            shutil.copyfileobj(src, dst, 1024**2)
    with (bundle / NAME).open("xb") as out:
        out.write(blob)
    return Seal(
        str(run.id),
        str(run.session_id),
        run.fence,
        index["manifest"],
        hashlib.sha256(blob).hexdigest(),
    )


def _unpack(bundle: Path, seal: Seal) -> tuple[dict[str, Any], BytesIO]:
    blob = _sealed_bytes(bundle, NAME, _MAX_DATA)
    if not blob.startswith(_MAGIC) or hashlib.sha256(blob).hexdigest() != seal.digest:
        raise ValueError("封装版本或摘要不符")
    decoder = zlib.decompressobj()
    try:
        raw = decoder.decompress(blob[len(_MAGIC) :], 4 + _MAX_INDEX + _MAX_DATA)
    except zlib.error as exc:
        raise ValueError("封装压缩数据损坏") from exc
    size = int.from_bytes(raw[:4])
    if (
        not decoder.eof
        or decoder.unused_data
        or not 0 < size <= _MAX_INDEX
        or not 0 < len(raw) - 4 - size <= _MAX_DATA
    ):
        raise ValueError("封装长度不符")
    index = json.loads(raw[4 : 4 + size])
    if (index["run"], index["session"], index["fence"], index["manifest"]) != (
        seal.run,
        seal.session,
        seal.fence,
        seal.manifest,
    ):
        raise ValueError("封装场次或代次不符")
    return index, BytesIO(raw[4 + size :])


def _split(source: Path, output: Path, proof: InputEvidence) -> None:
    with source.open("rb") as data:
        for path, size in zip(proof.paths(output), proof.parts or (proof.size,), strict=True):
            with path.open("xb") as part:
                while size:
                    chunk = data.read(min(1024**2, size))
                    if not chunk:
                        raise ValueError("重建分卷不足")
                    part.write(chunk)
                    size -= len(chunk)
        if data.read(1):
            raise ValueError("重建分卷过长")


def rebuild(bundle: Path, seal: Seal, output: Path) -> None:
    """只认已绑定的封装文件和顺序编号的 MKV。无原件路径、数据库或降级读取。"""
    _blank(output)
    index, headers = _unpack(bundle, seal)
    videos = tuple(Video(**v) for v in index["videos"])
    proof = InputEvidence.from_metadata(index["input_capture"])
    if (
        not videos
        or proof.name != INPUT_NAME
        or proof.media_format != "flv"
        or proof.size > _MAX_INPUT
    ):
        raise ValueError("独立重建输入不合法")
    if (
        len(index["segments"]) != len(videos) + len(index["spool_sha256"])
        or not index["spool_sha256"]
    ):
        raise ValueError("分片清单不完整")
    if {path.name for path in bundle.iterdir()} != {NAME, *(v.name for v in videos)}:
        raise ValueError("独立目录只允许 MKV 和封装文件")
    for i, v in enumerate(videos):
        if v.name != f"video-{i:06d}.mkv":
            raise ValueError("正式录像片序不符")
        digest, *_, length = _fingerprint(bundle, v.name)
        if (digest, length) != (v.digest, v.size):
            raise ValueError("正式录像摘要不符")
    if shutil.disk_usage(output).free < 5 * 1024**3 + 5 * proof.size:
        raise ValueError("独立重建空间不足")
    with TemporaryDirectory(dir=output) as tmp:
        restored = Path(tmp) / "restored.flv"
        with TemporaryFile(dir=tmp) as video, TemporaryFile(dir=tmp) as audio:
            _extract(bundle, videos, video, audio)
            with restored.open("xb") as dst:
                _transfer(headers, dst, {9: video, 8: audio})
        if _fingerprint(Path(tmp), restored.name)[0] != proof.digest:
            raise ValueError("原始 FLV 未能逐字节还原")
        _split(restored, output, proof)
        if _part_hashes(output, proof) != index["parts"]:
            raise ValueError("重建分卷摘要不符")
        normalized = Path(tmp) / "normalized.flv"
        _normalize(restored, normalized)
        _segment(normalized, output)
        _check_segments(output, index, videos)
