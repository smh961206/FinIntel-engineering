"""短引用必须同时核对位置、顺序和校对版本。"""

from uuid import uuid4

from finintel.ai.models import PromptAnchor
from finintel.ai.resources import canonical_sha256
from finintel.runtime.review_evidence import page_included
from finintel.timeline.coverage import Line


def test_short_refs_require_exact_versions_and_order() -> None:
    lines = tuple(
        Line(
            anchor_id=uuid4(),
            raw_version_id=uuid4(),
            corrected_version_id=uuid4(),
            raw_text="相同句子",
            text="相同句子",
            precision="segment",
            start_ms=i * 100,
            end_ms=i * 100 + 100,
        )
        for i in range(2)
    )
    hashes = [
        canonical_sha256(
            PromptAnchor(
                ref=f"s{i}",
                text=line.raw_text,
                location={
                    "start_ms": line.start_ms,
                    "end_ms": line.end_ms,
                    "precision": line.precision,
                    "original_ref": str(line.anchor_id),
                },
            ).model_dump(mode="json")
        )
        for i, line in enumerate(lines, 1)
    ]
    versions = sorted(
        str(v) for line in lines for v in (line.raw_version_id, line.corrected_version_id)
    )
    manifest = {"anchors": {"hashes": hashes, "count": 2}, "input_version_ids": versions}
    assert page_included(manifest, lines)
    assert not page_included(manifest, lines[::-1])
    assert not page_included({**manifest, "input_version_ids": versions[:-1]}, lines)
    assert not page_included(manifest, (lines[0], lines[0]))


def test_legacy_page_order_and_versions() -> None:
    from typing import Any

    from finintel.runtime.legacy_page_review import covering_pages

    def segment(keys: str) -> dict[str, Any]:
        return {
            "anchors": {"count": len(keys), "hashes": list(keys)},
            "input_version_ids": list(keys),
        }

    one, two = uuid4(), uuid4()
    src = segment("abcd")
    first = (1, one, segment("xa"))
    second = (2, two, segment("bcdy"))
    assert covering_pages(src, [second, first]) == [str(one), str(two)]
    assert covering_pages(src, [first]) == []
    assert covering_pages(src, [first, first, second]) == []
    assert covering_pages(src, [first, (3, two, segment("bcd"))]) == []
    for bad in ["bcdc", "bdc", "bc", "abcd"]:
        assert covering_pages(src, [first, (2, two, segment(bad))]) == []
    assert (
        covering_pages(src, [first, (2, two, {**segment("bcd"), "input_version_ids": ["b"]})]) == []
    )
