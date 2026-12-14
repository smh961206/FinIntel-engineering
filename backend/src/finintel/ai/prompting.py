"""Trusted prompt compilation and transactional prompt version publishing."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import PromptTemplate, PromptVersion


class PromptCompileError(ValueError):
    """A safe validation failure before any provider call."""


class PromptVersionConflict(RuntimeError):
    """The expected published revision changed before publication."""


class ContentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PromptAnchor(ContentModel):
    ref: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=20_000)
    location: dict[str, Any]


class PromptEvidence(ContentModel):
    ref: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=20_000)
    metadata: dict[str, Any]


class PromptEntity(ContentModel):
    ref: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=4_000)
    namespace: str = Field(min_length=1, max_length=4_000)
    code: str | None = Field(default=None, min_length=1, max_length=128)


class PromptGlossaryItem(ContentModel):
    term: str = Field(min_length=1, max_length=4_000)
    aliases: tuple[str, ...] = ()


class MissingRange(ContentModel):
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=4_000)

    @model_validator(mode="after")
    def end_after_start(self) -> MissingRange:
        if self.end_ms <= self.start_ms:
            raise ValueError("missing range end must be after start")
        return self


class PromptEnvelope(ContentModel):
    task_code: str = Field(min_length=1, max_length=128)
    mode: Literal["pipeline", "knowledge", "web", "deep"]
    as_of: datetime
    knowledge_cutoff: datetime | None
    payload: dict[str, Any]
    anchors: tuple[PromptAnchor, ...] = ()
    evidence: tuple[PromptEvidence, ...] = ()
    entities: tuple[PromptEntity, ...] = ()
    glossary: tuple[PromptGlossaryItem, ...] = ()
    creator_context: dict[str, Any] = Field(default_factory=dict)
    user_preferences: dict[str, Any] = Field(default_factory=dict)
    missing_ranges: tuple[MissingRange, ...] = ()


class PromptTemplateSpec(ContentModel):
    code: str = Field(pattern=r"^PT-[0-9]{3}$")
    name: str
    version: str
    path: str
    required_payload_keys: tuple[str, ...]
    output_schema: str
    model_role: str
    allowed_tools: tuple[str, ...] = ()
    allowed_modes: tuple[str, ...]
    planning_tools: tuple[str, ...] = ()
    thinking: str


class PromptManifest(ContentModel):
    version: str
    status: str
    layers: tuple[str, ...]
    input_schema: str
    templates: tuple[PromptTemplateSpec, ...]

    @model_validator(mode="after")
    def unique_templates(self) -> PromptManifest:
        codes = [template.code for template in self.templates]
        if len(codes) != len(set(codes)):
            raise ValueError("prompt template codes must be unique")
        return self


class ModelRole(ContentModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    model_id: str | None = None
    transport: str | None = None
    thinking: str | bool | None = None


class ModelCatalog(ContentModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    version: str
    provider: str
    roles: dict[str, ModelRole]


class CompiledPrompt(ContentModel):
    template_code: str
    template_version: str
    model_role: str
    model_id: str | None
    system_message: str
    data_message: str
    output_schema: dict[str, Any]
    allowed_tools: tuple[str, ...]
    input_manifest: dict[str, Any]
    prompt_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    schema_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


def _sha256_json(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class PromptCompiler:
    """Compile only trusted static template text plus a JSON data message."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.manifest = self._load_manifest()
        self.model_catalog = self._load_models()
        self._templates = {template.code: template for template in self.manifest.templates}
        self._layers = tuple(self._read_relative(path) for path in self.manifest.layers)
        self._input_schema = json.loads(self._read_relative(self.manifest.input_schema))
        self.input_schema_hash = _sha256_json(self._input_schema)

    def compile(self, envelope: PromptEnvelope) -> CompiledPrompt:
        try:
            template = self._templates[envelope.task_code]
        except KeyError as error:
            raise PromptCompileError(f"unknown prompt template: {envelope.task_code}") from error
        if envelope.mode not in template.allowed_modes:
            raise PromptCompileError(f"mode {envelope.mode} is not allowed for {template.code}")
        missing_keys = set(template.required_payload_keys) - set(envelope.payload)
        if missing_keys:
            raise PromptCompileError(
                "missing required payload keys: " + ", ".join(sorted(missing_keys))
            )
        if template.model_role not in self.model_catalog.roles:
            raise PromptCompileError(
                f"unknown model role {template.model_role} for {template.code}"
            )

        task_text = self._read_relative(template.path)
        if any(marker in task_text for marker in ("{{", "}}", "{%", "%}")):
            raise PromptCompileError("dynamic template expressions are not permitted")

        output_schema = json.loads(self._read_relative(template.output_schema))
        schema_hash = _sha256_json(output_schema)
        schema_text = json.dumps(
            output_schema,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        system_message = (
            "\n\n".join((*self._layers, task_text))
            + "\n\n输出必须严格匹配以下 JSON Schema：\n"
            + schema_text
        )
        manifest_value = envelope.model_dump(mode="json")
        data_message = json.dumps(
            manifest_value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        prompt_hash = _sha256_json(
            {
                "manifest_version": self.manifest.version,
                "template_code": template.code,
                "template_version": template.version,
                "template_hash": hashlib.sha256(task_text.encode("utf-8")).hexdigest(),
                "layer_hashes": [
                    hashlib.sha256(layer.encode("utf-8")).hexdigest() for layer in self._layers
                ],
                "schema_hash": schema_hash,
                "input_manifest": manifest_value,
            }
        )
        return CompiledPrompt(
            template_code=template.code,
            template_version=template.version,
            model_role=template.model_role,
            model_id=self.model_catalog.roles[template.model_role].model_id,
            system_message=system_message,
            data_message=data_message,
            output_schema=cast(dict[str, Any], output_schema),
            allowed_tools=template.allowed_tools,
            input_manifest=manifest_value,
            prompt_hash=prompt_hash,
            schema_hash=schema_hash,
        )

    def _load_manifest(self) -> PromptManifest:
        payload = yaml.safe_load(
            (self.root / "prompts" / "manifest.yaml").read_text(encoding="utf-8")
        )
        if not isinstance(payload, dict):
            raise PromptCompileError("prompt manifest must be an object")
        return PromptManifest.model_validate(payload)

    def _load_models(self) -> ModelCatalog:
        payload = yaml.safe_load(
            (self.root / "config" / "ai" / "models.yaml").read_text(encoding="utf-8")
        )
        if not isinstance(payload, dict):
            raise PromptCompileError("model catalog must be an object")
        return ModelCatalog.model_validate(payload)

    def _read_relative(self, relative_path: str) -> str:
        path = (self.root / relative_path).resolve()
        if self.root not in path.parents:
            raise PromptCompileError("prompt resource path escapes the repository")
        try:
            return path.read_text(encoding="utf-8")
        except OSError as error:
            raise PromptCompileError(f"cannot read prompt resource: {relative_path}") from error


class PromptVersionService:
    """Create drafts and publish against an explicit current-version expectation."""

    async def create_draft(
        self,
        session: AsyncSession,
        *,
        template_id: uuid.UUID,
        body: str,
        variables: dict[str, Any],
        output_schema: dict[str, Any],
    ) -> PromptVersion:
        if not body.strip():
            raise ValueError("prompt body cannot be empty")
        template = await session.scalar(
            select(PromptTemplate).where(PromptTemplate.id == template_id).with_for_update()
        )
        if template is None:
            raise LookupError("prompt template does not exist")
        latest_revision = await session.scalar(
            select(func.max(PromptVersion.revision)).where(PromptVersion.template_id == template_id)
        )
        version = PromptVersion(
            template_id=template_id,
            revision=int(latest_revision or 0) + 1,
            body=body,
            variables=variables,
            output_schema=output_schema,
            state="draft",
        )
        session.add(version)
        await session.flush()
        return version

    async def publish(
        self,
        session: AsyncSession,
        *,
        version_id: uuid.UUID,
        expected_current_version_id: uuid.UUID | None,
    ) -> PromptVersion:
        version = await session.scalar(select(PromptVersion).where(PromptVersion.id == version_id))
        if version is None:
            raise LookupError("prompt version does not exist")
        template = await session.scalar(
            select(PromptTemplate).where(PromptTemplate.id == version.template_id).with_for_update()
        )
        if template is None:
            raise LookupError("prompt template does not exist")
        version = await session.scalar(
            select(PromptVersion).where(PromptVersion.id == version_id).with_for_update()
        )
        if version is None:
            raise LookupError("prompt version does not exist")
        if version.state != "draft":
            raise PromptVersionConflict("only a draft prompt version can be published")

        current = await session.scalar(
            select(PromptVersion)
            .where(
                PromptVersion.template_id == template.id,
                PromptVersion.state == "published",
            )
            .with_for_update()
        )
        current_id = None if current is None else current.id
        if current_id != expected_current_version_id:
            raise PromptVersionConflict("published prompt revision changed")
        if current is not None:
            current.state = "retired"
        version.state = "published"
        version.published_at = datetime.now(UTC)
        await session.flush()
        return version


__all__ = [
    "CompiledPrompt",
    "PromptCompileError",
    "PromptCompiler",
    "PromptEnvelope",
    "PromptVersionConflict",
    "PromptVersionService",
]
