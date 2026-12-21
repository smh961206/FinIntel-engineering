"""只读缓存版本隔离、越界与损坏回退。"""

import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest

from finintel.transcription import alignment


def test_alignment_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(alignment, "CACHE", tmp_path)
    content, segment, raw, corrected = [uuid4() for _ in range(4)]
    args = (content, segment, raw, corrected, 10, 1000, "一😀二")
    key = hashlib.sha256(
        json.dumps(
            [str(content), str(segment), str(raw), str(corrected), 10, 1000, "一😀二"],
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    path = tmp_path / (key + ".json")

    def cache(words: list[list[int]]) -> None:
        path.write_text(json.dumps({"revision": alignment.MODEL_REV, "key": key, "words": words}))

    assert not alignment.read_alignment(*args)
    cache([[0, 1, 40, 260], [2, 3, 300, 510]])
    assert [t.offset for t in alignment.read_alignment(*args)] == [0, 2]
    assert not alignment.read_alignment(content, segment, raw, uuid4(), 10, 1000, "一😀二")
    for times in (
        [[0, 4, 40, 300]],
        [[0, 2, 10, 500], [1, 2, 480, 710]],
        [[0, 2, 60, 1001]],
        [[0, 2, 500, 499]],
    ):
        cache(times)
        assert not alignment.read_alignment(*args)
    path.write_bytes(b"{")
    assert not alignment.read_alignment(*args)
