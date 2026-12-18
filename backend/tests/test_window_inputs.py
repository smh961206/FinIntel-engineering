from uuid import uuid4

import pytest

from finintel.timeline.trigger import _windows


def test_shared_anchor_stays_in_one_window() -> None:
    base = uuid4()
    keys = [uuid4() for _ in range(7)]
    anchors = [uuid4() for _ in range(6)]
    refs = [*anchors, anchors[0]]
    entries = {str(k): [str(a)] for k, a in zip(keys, refs, strict=True)}
    first, second = _windows(base, keys, entries, set(anchors))
    assert first.entry_keys == (*keys[:4], keys[6])
    assert first.anchor_ids == tuple(anchors[:4])
    assert second.entry_keys == tuple(keys[4:6])
    assert second.anchor_ids == tuple(anchors[4:])


def test_never_truncate_shared_evidence() -> None:
    keys = [uuid4() for _ in range(6)]
    anchor = uuid4()
    with pytest.raises(ValueError, match="超出窗口"):
        _windows(uuid4(), keys, {str(k): [str(anchor)] for k in keys}, {anchor})
