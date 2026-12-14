"""Strict JSON, reference and domain semantic validation for AI proposals."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError, ValidationError
from pydantic import BaseModel, ConfigDict, Field


class DuplicateJsonKeyError(ValueError):
    """The model emitted ambiguous JSON with duplicate object keys."""


class SemanticValidationError(ValueError):
    """The proposal is structurally valid JSON but violates host semantics."""


class ValidationContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    anchors: frozenset[str] = frozenset()
    evidence: frozenset[str] = frozenset()
    entities: frozenset[str] = frozenset()
    local_keys: frozenset[str] = frozenset()
    raw_segments: Mapping[str, str] = Field(default_factory=dict)


class RefInventory(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    anchors: frozenset[str] = frozenset()
    evidence: frozenset[str] = frozenset()
    entities: frozenset[str] = frozenset()

    @classmethod
    def from_envelope(cls, payload: Mapping[str, Any]) -> RefInventory:
        anchors = {
            str(item["ref"])
            for item in payload.get("anchors", [])
            if isinstance(item, Mapping) and "ref" in item
        }
        evidence = {
            str(item["ref"])
            for item in payload.get("evidence", [])
            if isinstance(item, Mapping) and "ref" in item
        }
        entities = {
            str(item["ref"])
            for item in payload.get("entities", [])
            if isinstance(item, Mapping) and "ref" in item
        }
        return cls(
            anchors=frozenset(anchors),
            evidence=frozenset(evidence),
            entities=frozenset(entities),
        )


class ValidatedProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: dict[str, Any]
    schema_id: str
    schema_hash: str
    canonical_hash: str


@dataclass(slots=True)
class OutputValidator:
    root: Path
    _schemas: dict[str, dict[str, Any]] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        self.root = self.root.resolve()

    def validate(
        self,
        raw: str,
        *,
        schema_ref: str,
        context: ValidationContext | None = None,
    ) -> ValidatedProposal:
        schema = self._schema(schema_ref)
        schema_id = str(schema.get("$id", schema_ref))
        schema_hash = _sha256_json(schema)
        value = parse_json_object(raw)
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        errors = sorted(validator.iter_errors(value), key=lambda item: list(item.path))
        if errors:
            first = _safe_validation_error(errors[0])
            raise SemanticValidationError(first)
        selected_context = context or ValidationContext()
        self._validate_refs(value, selected_context)
        self._validate_local_keys(value)
        self._validate_schema_semantics(schema_id=schema_id, value=value, context=selected_context)
        return ValidatedProposal(
            value=value,
            schema_id=schema_id,
            schema_hash=schema_hash,
            canonical_hash=_sha256_json(value),
        )

    def _schema(self, schema_ref: str) -> dict[str, Any]:
        if schema_ref in self._schemas:
            return self._schemas[schema_ref]
        path = (self.root / schema_ref).resolve()
        if self.root not in path.parents:
            raise ValueError("schema path escapes the repository")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("JSON Schema root must be an object")
        try:
            Draft202012Validator.check_schema(payload)
        except SchemaError as error:
            raise ValueError("invalid JSON Schema 2020-12") from error
        self._schemas[schema_ref] = payload
        return payload

    def _validate_refs(self, value: Any, context: ValidationContext) -> None:
        for key, refs in _ref_occurrences(value):
            allowed = context.anchors
            if "evidence" in key:
                allowed = context.evidence
            elif "entity" in key:
                allowed = context.entities
            elif key != "ref":
                allowed = (
                    context.anchors
                    | context.evidence
                    | context.entities
                    | frozenset(context.raw_segments)
                )
            unknown = [ref for ref in refs if ref not in allowed]
            if unknown:
                raise SemanticValidationError(
                    f"unknown reference in {key}: {', '.join(sorted(unknown))}"
                )

    def _validate_local_keys(self, value: Any) -> None:
        keys: list[str] = []

        def visit(item: Any) -> None:
            if isinstance(item, dict):
                if "local_key" in item and isinstance(item["local_key"], str):
                    keys.append(item["local_key"])
                for nested in item.values():
                    visit(nested)
            elif isinstance(item, list):
                for nested in item:
                    visit(nested)

        visit(value)
        if len(keys) != len(set(keys)):
            raise SemanticValidationError("local_key values must be unique within a proposal")

    def _validate_schema_semantics(
        self,
        *,
        schema_id: str,
        value: dict[str, Any],
        context: ValidationContext,
    ) -> None:
        if schema_id.endswith("/schemas/ai/report/1.0.0"):
            for index, section in enumerate(value.get("sections", [])):
                if section["kind"] == "creator_statement" and not section["anchor_refs"]:
                    raise SemanticValidationError(
                        f"report section {index} creator statement requires an anchor"
                    )
                if section["kind"] == "verified_fact" and not section["evidence_refs"]:
                    raise SemanticValidationError(
                        f"report section {index} verified fact requires evidence"
                    )
        if schema_id.endswith("/schemas/ai/transcript-correction/1.0.0"):
            self._validate_transcript_edits(value, context)

    def _validate_transcript_edits(
        self,
        value: dict[str, Any],
        context: ValidationContext,
    ) -> None:
        for segment in value.get("segments", []):
            segment_ref = str(segment["segment_ref"])
            raw = context.raw_segments.get(segment_ref)
            if raw is None:
                raise SemanticValidationError(
                    f"raw transcript for segment {segment_ref} is unavailable"
                )
            edits = sorted(
                segment.get("edits", []),
                key=lambda item: (int(item["start"]), int(item["end"])),
            )
            previous_end = 0
            for edit in edits:
                start = int(edit["start"])
                end = int(edit["end"])
                if start > end or start < previous_end or end > len(raw):
                    raise SemanticValidationError(
                        f"segment {segment_ref} contains overlapping or out-of-range edits"
                    )
                if raw[start:end] != edit["original"]:
                    raise SemanticValidationError(
                        f"segment {segment_ref} edit original text does not match"
                    )
                previous_end = end
            corrected = raw
            for edit in reversed(edits):
                corrected = (
                    corrected[: int(edit["start"])]
                    + str(edit["replacement"])
                    + corrected[int(edit["end"]) :]
                )
            if corrected != segment["corrected_text"]:
                raise SemanticValidationError(
                    f"segment {segment_ref} edits do not replay to corrected_text"
                )


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateJsonKeyError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def parse_json_object(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw, object_pairs_hook=_no_duplicate_keys)
    except DuplicateJsonKeyError:
        raise
    except json.JSONDecodeError as error:
        raise SemanticValidationError("proposal is not valid JSON") from error
    if not isinstance(value, dict):
        raise SemanticValidationError("proposal JSON root must be an object")
    return value


def _ref_occurrences(value: Any, key: str = "") -> list[tuple[str, list[str]]]:
    found: list[tuple[str, list[str]]] = []
    if isinstance(value, dict):
        for child_key, child in value.items():
            found.extend(_ref_occurrences(child, child_key))
    elif isinstance(value, list):
        for child in value:
            found.extend(_ref_occurrences(child, key))
    elif isinstance(value, str) and (key == "ref" or key.endswith("_ref") or key.endswith("_refs")):
        found.append((key, [value]))
    return found


def _safe_validation_error(error: ValidationError) -> str:
    location = ".".join(str(part) for part in error.absolute_path)
    suffix = f" at {location}" if location else ""
    return f"JSON Schema validation failed{suffix}: {error.message}"


def _sha256_json(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


__all__ = [
    "DuplicateJsonKeyError",
    "OutputValidator",
    "RefInventory",
    "SemanticValidationError",
    "ValidatedProposal",
    "ValidationContext",
    "parse_json_object",
]
