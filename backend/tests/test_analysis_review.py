from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from finintel.ai.models import PromptAnchor, PromptEnvelope, RunMode
from finintel.ai.prompt_review import REAL_KINDS, ReviewWrite, validate_domain
from finintel.ai.resources import canonical_sha256
from finintel.timeline.review import verify_input


def sample(code: str) -> PromptEnvelope:
    return PromptEnvelope(
        task_code=code,
        mode=RunMode.PIPELINE,
        as_of=datetime.now(UTC),
        knowledge_cutoff=None,
        payload={"allowed_operations": ["APPEND"]},
        anchors=tuple(PromptAnchor(ref=r, text=r, location={}) for r in ("a", "b")),
    )


@pytest.mark.parametrize("code", ["PT-003", "PT-010", "PT-025", "PT-026", "PT-027"])
def test_scoped_source_and_fixed_versions(code: str) -> None:
    body = ReviewWrite(
        candidate_version_id=uuid4(),
        baseline_version_id=uuid4(),
        task_code=code,
        mode="provider",
        source_run_id=uuid4(),
        max_cost_cny=Decimal("0.1"),
    )
    assert REAL_KINDS[code].startswith("prompt.test.")
    for key in ("max_cost_cny", "source_run_id"):
        with pytest.raises(ValidationError):
            ReviewWrite.model_validate(body.model_dump(exclude={key}))
    env = sample(code)
    digest = canonical_sha256(env.model_dump(mode="json"))
    ids = (uuid4(), uuid4())
    verify_input(env, digest, ids, ids)
    with pytest.raises(ValueError, match="重建"):
        verify_input(env, digest, ids, ids[::-1])
    with pytest.raises(ValueError, match="重建"):
        verify_input(env.model_copy(update={"payload": {"extra": 1}}), digest, ids, ids)


def test_timeline_review_requires_all_anchors() -> None:
    env = sample("PT-003")
    entry = {"anchor_refs": ["a", "b"], "state": "closed"}
    validate_domain("PT-003", env, {"operations": [{"op": "APPEND", "entry": entry}]})
    validate_domain("PT-004", sample("PT-004"), {"entries": [entry]})
    with pytest.raises(ValueError, match="新增片段"):
        validate_domain(
            "PT-003", env, {"operations": [{"op": "APPEND", "entry": {"anchor_refs": ["a", "a"]}}]}
        )
    with pytest.raises(ValueError, match="不允许"):
        validate_domain("PT-003", env, {"operations": [{"op": "DELETE"}]})
    with pytest.raises(ValueError, match="有序闭合"):
        validate_domain(
            "PT-004", sample("PT-004"), {"entries": [{**entry, "anchor_refs": ["b", "a"]}]}
        )
