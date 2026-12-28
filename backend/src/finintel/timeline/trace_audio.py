"""报告音频只读快照。按封存摘要定位，绝不使用数据库中的路径打开文件。"""

import errno
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from finintel.db.models import MediaArtifact, MediaBlob, MediaSegment
from finintel.recording.access import lock_fd
from finintel.recording.diagnostics import _folder
from finintel.transcription import AudioSegment

type AudioStatus = Literal[
    "NOT_CHECKED", "VERIFIED", "MISSING", "EXPIRED", "RELEASED", "UNAVAILABLE", "UNSAFE", "CORRUPT"
]


@dataclass(frozen=True)
class AudioProbe:
    digest: str
    size: int
    run_id: UUID
    sequence_no: int
    start_ms: int
    end_ms: int
    samples: int

    def check(self, root: Path) -> AudioStatus:
        if (
            not re.fullmatch(r"[a-f0-9]{64}", self.digest)
            or not root.is_absolute()
            or ".." in root.parts
        ):
            return "UNSAFE"
        name = self.digest + ".wav"
        try:
            with _folder(root / "audio" / self.digest[:2]) as folder:
                before = os.stat(name, dir_fd=folder, follow_symlinks=False)
                if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                    return "UNSAFE"
                if before.st_size != self.size:
                    return "CORRUPT"
                fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=folder)
                with os.fdopen(fd, "rb") as stream:
                    lock_fd(fd)
                    if not os.path.samestat(before, os.fstat(fd)):
                        return "UNAVAILABLE"
                    data = stream.read(self.size + 1)
                after = os.stat(name, dir_fd=folder, follow_symlinks=False)
                if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
                    return "UNAVAILABLE"
            audio = AudioSegment.from_wav(
                data,
                run_id=self.run_id,
                seq=self.sequence_no,
                start_ms=self.start_ms,
                sample_count=self.samples,
            )
            if audio.sha256 != self.digest or audio.end_ms != self.end_ms:
                return "CORRUPT"
            return "VERIFIED"
        except FileNotFoundError:
            return "MISSING"
        except OSError as exc:
            return "UNSAFE" if exc.errno in (errno.ELOOP, errno.ENOTDIR) else "UNAVAILABLE"
        except ValueError:
            return "CORRUPT"


def prepare_audio(
    segment: MediaSegment, artifact: MediaArtifact, blob: MediaBlob, held: bool, now: datetime
) -> AudioStatus | AudioProbe:
    if artifact.released_at or blob.deleted_at or blob.state in ("deleting", "deleted"):
        return "RELEASED"
    if artifact.expires_at and artifact.expires_at <= now and not artifact.pinned and not held:
        return "EXPIRED"
    if blob.state != "ready":
        return "MISSING" if blob.state == "missing" else "UNAVAILABLE"
    if blob.relative_path != f"audio/{blob.sha256[:2]}/{blob.sha256}.wav":
        return "UNSAFE"
    pts = segment.source_pts
    samples = pts.get("sample_count") if isinstance(pts, dict) else None
    if (
        not isinstance(samples, int)
        or isinstance(samples, bool)
        or not 0 < samples <= 120 * 16000
        or pts.get("sample_rate") != 16000
        or blob.mime_type != "audio/wav"
        or blob.size_bytes != 44 + 2 * samples
    ):
        return "CORRUPT"
    return AudioProbe(
        blob.sha256,
        blob.size_bytes,
        segment.run_id,
        segment.sequence_no,
        segment.start_ms,
        segment.end_ms,
        samples,
    )
