"""重发授权前只接受受控卷上与登记内容一致的音频。"""

import hashlib
from pathlib import Path
from uuid import uuid4

import pytest

from finintel.transcription import AudioSegment
from finintel.transcription.persistence import Input
from finintel.transcription.reschedule import _verify_wav


def test_absent_or_redirected_audio_is_rejected(tmp_path: Path) -> None:
    data = bytes(76)
    digest = hashlib.sha256(data).hexdigest()
    spec = Input(
        content_id=uuid4(),
        artifact_id=uuid4(),
        audio=AudioSegment(uuid4(), 0, 0, 16, digest),
        sequence_no=0,
        signature="fixture",
    )
    with pytest.raises(ValueError, match="不可用"):
        _verify_wav(tmp_path, spec)
    source = tmp_path / "source.wav"
    source.write_bytes(data)
    target = tmp_path / "audio" / digest[:2] / (digest + ".wav")
    target.parent.mkdir(parents=True)
    target.symlink_to(source)
    with pytest.raises(ValueError, match="不可用"):
        _verify_wav(tmp_path, spec)
