from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from finintel.ai.errors import PromptTemplateUnsafe, PromptVariableError
from finintel.ai.models import PromptEnvelope, RunMode
from finintel.ai.prompts import PromptCompiler, PromptSnapshot
from finintel.ai.resources import AIResources
from finintel.db.models import PromptVersion

ROOT = Path(__file__).resolve().parents[2]


def resources() -> AIResources:
    return AIResources(ROOT)


def snapshot(code: str = "PT-020") -> PromptSnapshot:
    loaded = resources()
    spec = loaded.manifest.template(code)
    global_body = loaded.path("prompts/layers/global.md").read_text(encoding="utf-8")
    finance_body = loaded.path("prompts/layers/finance.md").read_text(encoding="utf-8")
    task_body = loaded.path(spec.path).read_text(encoding="utf-8")
    return PromptSnapshot(
        task=PromptVersion(
            id=uuid.uuid4(),
            template_id=uuid.uuid4(),
            revision=1,
            body=task_body,
            variables={},
            output_schema=loaded.schema(spec.output_schema),
            state="published",
        ),
        global_layer=PromptVersion(
            id=uuid.uuid4(),
            template_id=uuid.uuid4(),
            revision=1,
            body=global_body,
            variables={},
            output_schema={},
            state="published",
        ),
        finance_layer=PromptVersion(
            id=uuid.uuid4(),
            template_id=uuid.uuid4(),
            revision=1,
            body=finance_body,
            variables={},
            output_schema={},
            state="published",
        ),
        template=spec,
    )


def envelope(*, payload: dict[str, object] | None = None) -> PromptEnvelope:
    return PromptEnvelope(
        task_code="PT-020",
        mode=RunMode.KNOWLEDGE,
        as_of=datetime(2026, 1, 2, tzinfo=UTC),
        knowledge_cutoff=datetime(2026, 1, 1, tzinfo=UTC),
        payload=payload
        if payload is not None
        else {"question": "成交量如何？", "retrieval_results": []},
        anchors=(),
        evidence=(),
        entities=(),
    )


def test_compiler_keeps_trusted_instructions_before_untrusted_data() -> None:
    prompt = PromptCompiler(resources()).compile(snapshot(), envelope())

    assert len(prompt.prompt_version_ids) == 3
    assert len(prompt.prompt_hashes) == 3
    assert prompt.messages[0].trust == "trusted"
    assert prompt.messages[-1].trust == "untrusted_data"
    assert "宿主安全边界" in prompt.messages[0].content
    assert "成交量如何" not in prompt.messages[0].content
    assert "成交量如何" in prompt.messages[-1].content


def test_compiler_rejects_missing_manifest_payload_keys() -> None:
    with pytest.raises(PromptVariableError, match="question"):
        PromptCompiler(resources()).compile(snapshot(), envelope(payload={"retrieval_results": []}))


def test_compiler_rejects_any_template_language() -> None:
    source = snapshot()
    unsafe = PromptVersion(
        id=source.task.id,
        template_id=source.task.template_id,
        revision=1,
        body=source.task.body + "\n{{ 7 * 7 }}",
        variables={},
        output_schema=source.task.output_schema,
        state="published",
    )
    poisoned = PromptSnapshot(
        task=unsafe,
        global_layer=source.global_layer,
        finance_layer=source.finance_layer,
        template=source.template,
    )
    with pytest.raises(PromptTemplateUnsafe):
        PromptCompiler(resources()).compile(poisoned, envelope())


def test_prompt_input_schema_and_version_hashes_are_frozen() -> None:
    compiler = PromptCompiler(resources())
    first = compiler.compile(snapshot(), envelope())
    second = compiler.compile(snapshot(), envelope())
    assert first.prompt_hashes == second.prompt_hashes
    assert first.schema_hash == second.schema_hash
    assert first.host_safety_hash == second.host_safety_hash


def test_compiler_rejects_invalid_frozen_output_schema() -> None:
    source = snapshot()
    invalid = PromptVersion(
        id=source.task.id,
        template_id=source.task.template_id,
        revision=1,
        body=source.task.body,
        variables={},
        output_schema={"type": "not-a-json-schema-type"},
        state="published",
    )
    poisoned = PromptSnapshot(
        task=invalid,
        global_layer=source.global_layer,
        finance_layer=source.finance_layer,
        template=source.template,
    )
    with pytest.raises(PromptVariableError, match="output schema is invalid"):
        PromptCompiler(resources()).compile(poisoned, envelope())
