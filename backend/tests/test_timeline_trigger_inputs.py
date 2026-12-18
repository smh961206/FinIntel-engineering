"""离线修订的证据覆盖和历史兼容。"""

from uuid import uuid4

from finintel.db.models import DocumentVersion
from finintel.timeline import Batch
from finintel.timeline.revision import Inputs, covers_entries
from finintel.timeline.trigger import _changed, _validator


def test_unknown_is_not_an_empty_entity_set() -> None:
    anchor = uuid4()
    inputs = Inputs({}, {}, (), "digest", {anchor: "digest"})
    head = DocumentVersion(payload={})
    assert _changed(head, inputs) == set()
    head.payload["anchor_entity_hashes"] = {str(anchor): None}
    assert _changed(head, inputs) == {anchor}
    head.payload["anchor_entity_hashes"] = {str(anchor): "digest"}
    assert not _changed(head, inputs)
    head.payload["corrected_versions"] = {str(anchor): str(uuid4())}
    assert _changed(head, inputs) == {anchor}


def test_all_affected_topics_are_required() -> None:
    anchor = uuid4()
    entries = {"a": [str(anchor)], "b": [str(anchor)]}
    update = {
        "op": "UPDATE",
        "entry_ref": "a",
        "entry": {
            "anchor_refs": [str(anchor)],
            "heading": "更正",
            "summary": "修订摘要",
            "state": "open",
        },
    }
    batch = Batch(
        session_id=uuid4(),
        fence=1,
        anchor_ids=(anchor,),
        delta={"base_version_ref": str(uuid4()), "continuity_notes": [], "operations": [update]},
    )
    assert not covers_entries(batch, entries)
    batch.delta["operations"].append({**update, "entry_ref": "b"})
    assert _validator().is_valid(batch.delta)
    assert covers_entries(batch, entries)
    batch.delta["operations"][1]["entry"] = {"anchor_refs": [str(uuid4())]}
    assert not covers_entries(batch, entries)
