"""Validated access to the versioned AI resources in the repository."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field


class ResourceError(RuntimeError):
    pass


class ModelRoleConfig(BaseModel):
    model_config = ConfigDict(extra="allow")

    model_id: str | None = None
    transport: str | None = None
    thinking: str | bool | None = None
    optional_escalation: str | None = None


class ModelLimits(BaseModel):
    tool_rounds: int = Field(default=0, ge=0, le=24)
    tool_calls: int = Field(default=0, ge=0, le=24)
    input_tokens: int = Field(default=12_000, ge=1)
    output_tokens: int = Field(default=2500, ge=1)
    deadline_seconds: float = Field(default=90, gt=0, le=600)


DEFAULT_A_SHARE_PROVIDER: Literal["hithink"] = "hithink"


class ModelRegistryConfig(BaseModel):
    a_share_provider: Literal["hithink", "tushare"] = DEFAULT_A_SHARE_PROVIDER
    version: str
    status: str
    provider: str
    base_url: str | None = None
    secret_ref: str | None = None
    roles: dict[str, ModelRoleConfig]
    limits: dict[str, ModelLimits]
    retry: dict[str, Any] = Field(default_factory=dict)
    model_builtin_search: bool = False
    pricing: str | None = None


class ToolRegistryEntry(BaseModel):
    name: str
    version: str
    category: Literal["local", "web", "financial"]
    description: str
    input_schema: str
    result_schema: str
    timeout_seconds: float = Field(gt=0, le=600)
    max_calls_per_run: int = Field(ge=0, le=100)
    side_effect: Literal["read_only"]
    paid: bool | str


class ToolRegistryConfig(BaseModel):
    version: str
    default_deny: bool
    tools: tuple[ToolRegistryEntry, ...]


class PromptTemplateSpec(BaseModel):
    code: str = Field(pattern=r"^PT-[0-9]{3}$")
    name: str
    version: str
    path: str
    required_payload_keys: tuple[str, ...]
    output_schema: str
    model_role: str
    allowed_tools: tuple[str, ...]
    allowed_modes: tuple[Literal["pipeline", "knowledge", "web", "deep"], ...]
    planning_tools: tuple[str, ...]
    thinking: str | bool
    integration: Literal["pilot", "offline", "planned"] = "planned"
    business_rules_source: Literal["prompt", "host_compatibility"] = "host_compatibility"


class PromptManifest(BaseModel):
    version: str
    status: str
    layers: tuple[str, ...]
    input_schema: str
    templates: tuple[PromptTemplateSpec, ...]

    def template(self, code: str) -> PromptTemplateSpec:
        try:
            return next(item for item in self.templates if item.code == code)
        except StopIteration as error:
            raise ResourceError(f"prompt template is not declared: {code}") from error


def file_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_sha256(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


class AIResources:
    """Load immutable seed resources once per process."""

    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root.resolve()
        self.models = self._load_model_config()
        self.tools = self._load_tool_config()
        self.manifest = self._load_prompt_manifest()
        self._schemas = self._load_schemas()
        self._validate_references()

    def path(self, relative: str) -> Path:
        path = (self.repo_root / relative).resolve()
        try:
            path.relative_to(self.repo_root)
        except ValueError as error:
            raise ResourceError(f"AI resource escapes repository: {relative}") from error
        if not path.is_file():
            raise ResourceError(f"AI resource does not exist: {relative}")
        return path

    def schema(self, relative: str) -> dict[str, Any]:
        try:
            return self._schemas[relative]
        except KeyError as error:
            raise ResourceError(f"AI schema is not declared: {relative}") from error

    def schema_by_id(self, schema_id: str) -> dict[str, Any]:
        try:
            return next(
                schema for schema in self._schemas.values() if schema.get("$id") == schema_id
            )
        except StopIteration as error:
            raise ResourceError(f"unknown schema id: {schema_id}") from error

    def tool(self, name: str) -> ToolRegistryEntry:
        try:
            return next(item for item in self.tools.tools if item.name == name)
        except StopIteration as error:
            raise ResourceError(f"unknown tool: {name}") from error

    def _load_yaml(self, relative: str) -> dict[str, Any]:
        path = self.path(relative)
        try:
            value = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as error:
            raise ResourceError(f"invalid AI YAML: {relative}") from error
        if not isinstance(value, dict):
            raise ResourceError(f"AI YAML root must be an object: {relative}")
        return value

    def _load_model_config(self) -> ModelRegistryConfig:
        return ModelRegistryConfig.model_validate(self._load_yaml("config/ai/models.yaml"))

    def _load_tool_config(self) -> ToolRegistryConfig:
        return ToolRegistryConfig.model_validate(self._load_yaml("config/ai/tools.yaml"))

    def _load_prompt_manifest(self) -> PromptManifest:
        return PromptManifest.model_validate(self._load_yaml("prompts/manifest.yaml"))

    def _load_schemas(self) -> dict[str, dict[str, Any]]:
        schemas: dict[str, dict[str, Any]] = {}
        for relative in ("schemas/ai", "schemas/tools"):
            for path in sorted((self.repo_root / relative).glob("*.schema.json")):
                value = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(value, dict):
                    raise ResourceError(f"schema root must be an object: {path.name}")
                schemas[str(path.relative_to(self.repo_root))] = value
        return schemas

    def _validate_references(self) -> None:
        tool_names = {tool.name for tool in self.tools.tools}
        if len(tool_names) != 14 or len(self.tools.tools) != 14:
            raise ResourceError("tool registry must contain exactly 14 unique tools")
        if {item.code for item in self.manifest.templates} != {
            f"PT-{index:03d}" for index in range(1, 28)
        }:
            raise ResourceError("prompt manifest must contain PT-001 through PT-027")
        for template in self.manifest.templates:
            if template.model_role not in self.models.roles:
                raise ResourceError(f"unknown model role in {template.code}")
            if not set(template.allowed_tools + template.planning_tools) <= tool_names:
                raise ResourceError(f"unknown tool in {template.code}")
            self.path(template.path)
            self.schema(template.output_schema)
        self.path(self.manifest.input_schema)
        for layer in self.manifest.layers:
            self.path(layer)
        for tool in self.tools.tools:
            self.schema(tool.input_schema)
            self.schema(tool.result_schema)


__all__ = [
    "AIResources",
    "ModelLimits",
    "ModelRegistryConfig",
    "ModelRoleConfig",
    "PromptManifest",
    "PromptTemplateSpec",
    "ResourceError",
    "ToolRegistryConfig",
    "ToolRegistryEntry",
    "canonical_sha256",
    "file_sha256",
]
