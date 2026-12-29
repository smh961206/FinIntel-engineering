"""Strict JSON Schema and deterministic domain semantic validation."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from finintel.ai.errors import SchemaValidationError, SemanticValidationError, StrictJSONError
from finintel.ai.live_evidence import (
    CONTINUITY_POLICY,
    EVIDENCE_POLICY,
    broken_sentences,
    evidence_issues,
)
from finintel.ai.models import ApprovalSet, PromptEnvelope
from finintel.ai.prompt_governance import SINGLE_LIVE_WINDOW_POLICY
from finintel.ai.resources import AIResources
from finintel.ai.strict_json import parse_strict_json
from finintel.ai.summary_stages import (
    ISSUE_LOCATION,
    compact_summary_refs,
    edition_sources,
    full_chapter_page,
)
from finintel.ai.tools import ToolRegistry, ToolRunContext
from finintel.ai.upstream_evidence import (
    ALIAS_POLICY,
    BOUNDARY_POLICY,
    WINDOW_POLICY,
    unverified_terms,
)
from finintel.summary_focus import missing_focus
from finintel.summary_numbers import numbers, unsupported_fields

_NUMBER_PATTERN = re.compile(r"(?<![A-Za-z0-9_])-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    code: str
    path: str
    message: str


class SummaryValidationError(SemanticValidationError):
    """只允许宿主的 PT-010 校验代号和契约内字段位置进入运行诊断。"""

    def __init__(self, message: str, issues: list[ValidationIssue]) -> None:
        super().__init__(message)
        # 诊断最多展示四项，实际局部修复必须覆盖全部数字错误，不能忽略混合错误。
        self.number_fields = (
            tuple(i.path for i in issues) if all(i.code == "summary_number" for i in issues) else ()
        )
        self.locations = tuple(
            dict.fromkeys(
                f"{issue.code}@{issue.path}"
                for issue in issues
                if ISSUE_LOCATION.fullmatch(f"{issue.code}@{issue.path}")
            )
        )[:4]


class ChapterOmission(SemanticValidationError):
    """仅整页正文漏引。其余任一错误都不能使用此类型。"""

    def __init__(self, message: str, candidate: dict[str, Any]) -> None:
        super().__init__(message)
        self.candidate = candidate


@dataclass(frozen=True, slots=True)
class SemanticContext:
    envelope: PromptEnvelope
    base_version_ref: str | None
    approvals: ApprovalSet
    program_outcome: str | None = None
    restored_summary: bool = False
    template_body: str = ""


class OutputValidator:
    def __init__(self, resources: AIResources, tools: ToolRegistry) -> None:
        self.resources = resources
        self.tools = tools

    def parse(
        self,
        raw: str,
        *,
        schema_path: str,
    ) -> dict[str, Any]:
        try:
            value = parse_strict_json(raw)
        except StrictJSONError as error:
            raise SchemaValidationError(str(error)) from error
        if not isinstance(value, dict):
            raise SchemaValidationError("model output must be a JSON object")
        return self.validate_output(value, schema=self.resources.schema(schema_path))

    def validate_output(
        self,
        value: dict[str, Any],
        *,
        schema: dict[str, Any],
    ) -> dict[str, Any]:
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        errors = sorted(
            validator.iter_errors(value),
            key=lambda item: list(item.absolute_path),
        )
        if errors:
            formatted = []
            for schema_error in errors[:10]:
                path = ".".join(str(part) for part in schema_error.absolute_path) or "<root>"
                if (
                    schema_error.validator == "maxItems"
                    and schema.get("title") == "report"
                    and re.fullmatch(r"sections\.\d+\.anchor_refs", path)
                ):
                    formatted.append(
                        f"{path}: 本节有 {len(schema_error.instance)} 条引用，"
                        f"每节最多 {schema_error.validator_value} 条。"
                        "按原文主题拆成多个小节，逐节对应正文与引用，保留必需引用。"
                    )
                else:
                    formatted.append(f"{path}: {schema_error.message}")
            raise SchemaValidationError("; ".join(formatted))
        return value

    def semantic(
        self,
        task_code: str,
        output: dict[str, Any],
        context: SemanticContext,
        *,
        schema_path: str,
    ) -> None:
        issues: list[ValidationIssue] = []
        allowed = _allowed_references(context.envelope)
        _validate_references(output, allowed, issues)
        knowledge_cutoff = context.envelope.knowledge_cutoff or context.envelope.as_of
        _validate_temporal_values(output, knowledge_cutoff, issues)
        _validate_anchor_ranges(context.envelope, issues)
        _validate_entity_and_numeric_consistency(output, context.envelope, issues)
        if task_code in {"PT-001", "PT-002"}:
            _validate_transcript(output, context.envelope, issues)
        elif task_code == "PT-006":
            _validate_segment_coverage(output, context.envelope, issues)
        elif task_code == "PT-003":
            _validate_timeline_delta(output, context, issues)
            if not issues and EVIDENCE_POLICY in context.template_body:
                issues.extend(
                    ValidationIssue(*issue)
                    for issue in evidence_issues(
                        task_code,
                        output,
                        context.envelope,
                        strict_window=WINDOW_POLICY in context.template_body,
                    )
                )
        elif task_code == "PT-004":
            _validate_final_timeline(output, context.envelope, issues)
        elif task_code == "PT-025" and ALIAS_POLICY in context.template_body:
            for i in unverified_terms(context.envelope, output):
                issues.append(
                    ValidationIssue(
                        "term_pair",
                        f"proposals.{i}",
                        "无唯一可见的批准别名，改为 uncertain=true 或移除该提议。",
                    )
                )
        elif task_code == "PT-026":
            _validate_reading_layout(output, context.envelope, issues)
        elif task_code == "PT-009":
            _validate_verification(output, context, issues)
        elif task_code == "PT-015":
            _validate_prediction_review(output, context, issues)
        elif task_code == "PT-027":
            _validate_partial_report(output, issues)
        elif task_code in {"PT-010", "PT-011", "PT-013", "PT-017", "PT-018", "PT-019"}:
            _validate_report_evidence(output, issues)
            if task_code == "PT-010":
                if not issues and not context.restored_summary:
                    _validate_summary_numbers(output, context.envelope, issues)
                    # 在缺引分类前执行，防止含交易误述的分章走仅补引用的恢复分支。
                    if EVIDENCE_POLICY in context.template_body:
                        issues.extend(
                            ValidationIssue(*issue)
                            for issue in evidence_issues(task_code, output, context.envelope)
                        )
                _validate_live_summary(output, context.envelope, issues)
        elif task_code in {"PT-020", "PT-021", "PT-022"}:
            _validate_answer_evidence(output, issues)
        elif task_code in {"PT-008", "PT-023"}:
            _validate_tool_plan(
                output,
                context.envelope,
                context.approvals,
                self.tools,
                issues,
                schema_path=schema_path,
            )
        if not issues and task_code == "PT-026" and CONTINUITY_POLICY in context.template_body:
            broken = broken_sentences(
                context.envelope.payload,
                output["sentence_end_refs"],
                spoken=BOUNDARY_POLICY in context.template_body,
            )
            if broken:
                issues.append(
                    ValidationIssue(
                        "reading_continuity",
                        "sentence_end_refs",
                        "数字单位、条件或否定被拆开。请去掉对应句末和段末："
                        + ", ".join(broken[:20]),
                    )
                )
        if issues:
            message = "; ".join(
                f"{issue.code}@{issue.path}: {issue.message}" for issue in issues[:20]
            )
            if len(issues) == 1 and issues[0].code == "uncited_chapter_anchors":
                raise ChapterOmission(message, output)
            if task_code == "PT-010":
                raise SummaryValidationError(message, issues)
            raise SemanticValidationError(message)


@dataclass(frozen=True, slots=True)
class AllowedReferences:
    anchors: frozenset[str]
    evidence: frozenset[str]
    entities: frozenset[str]
    segments: frozenset[str]
    images: frozenset[str]
    creators: frozenset[str]
    payload_refs: dict[str, frozenset[str]]
    base_version_ref: str | None


def _allowed_references(envelope: PromptEnvelope) -> AllowedReferences:
    payload_refs: dict[str, set[str]] = {}
    for key, value in envelope.payload.items():
        if not (key.endswith("_ref") or key.endswith("_refs")):
            continue
        refs = set(_collect_string_values(value, key_hint=key))
        payload_refs.setdefault(key, set()).update(refs)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    for child_key, child_value in item.items():
                        if child_key.endswith("_ref") or child_key.endswith("_refs"):
                            payload_refs.setdefault(child_key, set()).update(
                                _collect_string_values(child_value, key_hint=child_key)
                            )
    creator_refs = payload_refs.get("creator_refs", set()) | payload_refs.get("creator_ref", set())
    creator_context_ref = envelope.creator_context.get("ref")
    if isinstance(creator_context_ref, str):
        creator_refs.add(creator_context_ref)
    return AllowedReferences(
        anchors=frozenset(anchor.ref for anchor in envelope.anchors),
        evidence=frozenset(item.ref for item in envelope.evidence),
        entities=frozenset(entity.ref for entity in envelope.entities),
        segments=frozenset(payload_refs.get("segment_refs", set()))
        | frozenset(payload_refs.get("segment_ref", set())),
        images=frozenset(payload_refs.get("image_refs", set()))
        | frozenset(payload_refs.get("image_ref", set())),
        creators=frozenset(creator_refs),
        payload_refs={key: frozenset(values) for key, values in payload_refs.items()},
        base_version_ref=None,
    )


def _validate_references(
    value: Any,
    allowed: AllowedReferences,
    issues: list[ValidationIssue],
    *,
    path: str = "",
) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            if key == "local_key" or key in {"request_ref", "base_version_ref"}:
                continue
            allowed_for_key = _allowed_for_key(key, allowed)
            if allowed_for_key is not None:
                refs = child if isinstance(child, list) else [child]
                for ref in refs:
                    if isinstance(ref, str) and ref not in allowed_for_key:
                        issues.append(
                            ValidationIssue(
                                code="unknown_ref",
                                path=child_path,
                                message=f"{ref} is not a host-registered reference",
                            )
                        )
            _validate_references(child, allowed, issues, path=child_path)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _validate_references(child, allowed, issues, path=f"{path}.{index}")


def _allowed_for_key(
    key: str,
    allowed: AllowedReferences,
) -> frozenset[str] | None:
    explicit = {
        "anchor_refs": allowed.anchors,
        "brief_anchor_refs": allowed.anchors,
        "evidence_refs": allowed.evidence,
        "brief_evidence_refs": allowed.evidence,
        "supporting_evidence_refs": allowed.evidence,
        "opposing_evidence_refs": allowed.evidence,
        "entity_ref": allowed.entities,
        "entity_refs": allowed.entities,
        "segment_ref": allowed.segments,
        "image_ref": allowed.images,
        "creator_ref": allowed.creators,
        "creator_refs": allowed.creators,
    }
    if key in explicit:
        return explicit[key]
    if key == "base_version_ref":
        if allowed.base_version_ref is None:
            return frozenset()
        return frozenset({allowed.base_version_ref})
    return allowed.payload_refs.get(key)


def _validate_temporal_values(
    value: Any,
    cutoff: datetime,
    issues: list[ValidationIssue],
    *,
    path: str = "",
) -> None:
    temporal_keys = {
        "published_at",
        "data_as_of",
        "event_at",
        "window_start",
        "window_end",
        "retrieved_at",
    }
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            if key in temporal_keys and isinstance(child, str):
                parsed = _parse_datetime(child)
                if parsed is None:
                    issues.append(
                        ValidationIssue(
                            code="invalid_time",
                            path=child_path,
                            message="timestamp must be a valid timezone-aware ISO-8601 value",
                        )
                    )
                elif key in {"published_at", "data_as_of", "event_at"} and parsed > cutoff:
                    issues.append(
                        ValidationIssue(
                            code="future_evidence",
                            path=child_path,
                            message="value is after the frozen knowledge cutoff",
                        )
                    )
            _validate_temporal_values(child, cutoff, issues, path=child_path)
        start = value.get("window_start")
        end = value.get("window_end")
        if isinstance(start, str) and isinstance(end, str):
            parsed_start, parsed_end = _parse_datetime(start), _parse_datetime(end)
            if parsed_start is not None and parsed_end is not None and parsed_end < parsed_start:
                issues.append(
                    ValidationIssue(
                        code="invalid_time_range",
                        path=path or "<root>",
                        message="window_end is before window_start",
                    )
                )
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _validate_temporal_values(child, cutoff, issues, path=f"{path}.{index}")


def _validate_anchor_ranges(
    envelope: PromptEnvelope,
    issues: list[ValidationIssue],
) -> None:
    for index, anchor in enumerate(envelope.anchors):
        start = anchor.location.get("start_ms")
        end = anchor.location.get("end_ms")
        char_start = anchor.location.get("char_start")
        char_end = anchor.location.get("char_end")
        if isinstance(start, int) and isinstance(end, int) and end <= start:
            issues.append(
                ValidationIssue(
                    code="invalid_anchor",
                    path=f"anchors.{index}.location",
                    message="end_ms must be greater than start_ms",
                )
            )
        if isinstance(char_start, int) and isinstance(char_end, int) and char_end <= char_start:
            issues.append(
                ValidationIssue(
                    code="invalid_anchor",
                    path=f"anchors.{index}.location",
                    message="char_end must be greater than char_start",
                )
            )


def _validate_entity_and_numeric_consistency(
    value: Any,
    envelope: PromptEnvelope,
    issues: list[ValidationIssue],
    *,
    path: str = "",
) -> None:
    anchor_text = {anchor.ref: anchor.text for anchor in envelope.anchors}
    entity_refs = {entity.ref for entity in envelope.entities}
    if isinstance(value, dict):
        local_entity_refs = set(_collect_string_values(value.get("entity_refs", [])))
        entity_ref = value.get("entity_ref")
        if isinstance(entity_ref, str):
            local_entity_refs.add(entity_ref)
        for ref in local_entity_refs:
            if ref not in entity_refs:
                issues.append(
                    ValidationIssue(
                        code="unknown_entity",
                        path=f"{path}.entity_ref",
                        message=f"{ref} is not a registered financial entity",
                    )
                )
        if value.get("claim_type") == "numeric" and value.get("quantity") is not None:
            quantity = _normalize_number(str(value["quantity"]))
            refs = _collect_string_values(value.get("anchor_refs", []))
            texts = [anchor_text.get(ref, "") for ref in refs if ref in anchor_text]
            normalized_text = " ".join(
                number
                for text in texts
                for number in _NUMBER_PATTERN.findall(_normalize_numeric_text(text))
            )
            if not texts or quantity not in normalized_text.split():
                issues.append(
                    ValidationIssue(
                        code="numeric_anchor_mismatch",
                        path=f"{path}.quantity",
                        message="numeric claim is not present in its frozen source anchors",
                    )
                )
        for key, child in value.items():
            _validate_entity_and_numeric_consistency(
                child,
                envelope,
                issues,
                path=f"{path}.{key}" if path else str(key),
            )
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _validate_entity_and_numeric_consistency(
                child,
                envelope,
                issues,
                path=f"{path}.{index}",
            )


def _validate_transcript(
    output: dict[str, Any],
    envelope: PromptEnvelope,
    issues: list[ValidationIssue],
) -> None:
    raw_by_ref: dict[str, str] = {}
    segments = envelope.payload.get("segments")
    if not isinstance(segments, list):
        issues.append(ValidationIssue("missing_segments", "payload.segments", "segments required"))
        return
    for index, segment in enumerate(segments):
        if not isinstance(segment, dict):
            continue
        ref, text = segment.get("segment_ref"), segment.get("raw_text")
        if isinstance(ref, str) and isinstance(text, str):
            raw_by_ref[ref] = text
        else:
            issues.append(
                ValidationIssue(
                    "invalid_segment",
                    f"payload.segments.{index}",
                    "segment requires segment_ref and raw_text",
                )
            )
    produced = output.get("segments")
    if not isinstance(produced, list):
        return
    seen: set[str] = set()
    for index, segment in enumerate(produced):
        if not isinstance(segment, dict):
            continue
        ref = segment.get("segment_ref")
        if not isinstance(ref, str) or ref not in raw_by_ref:
            continue
        if ref in seen:
            issues.append(
                ValidationIssue(
                    "duplicate_segment",
                    f"segments.{index}.segment_ref",
                    "each input segment must appear exactly once",
                )
            )
        seen.add(ref)
        raw = raw_by_ref[ref]
        edits = segment.get("edits")
        corrected = segment.get("corrected_text")
        if not isinstance(edits, list) or not isinstance(corrected, str):
            continue
        replay = raw
        ranges: list[tuple[int, int]] = []
        replay_valid = True
        for edit in edits:
            if not isinstance(edit, dict):
                replay_valid = False
                continue
            start, end = edit.get("start"), edit.get("end")
            original, replacement = edit.get("original"), edit.get("replacement")
            if (
                not isinstance(start, int)
                or not isinstance(end, int)
                or not isinstance(original, str)
                or not isinstance(replacement, str)
                or start < 0
                or end <= start
                or end > len(raw)
                or raw[start:end] != original
            ):
                replay_valid = False
                continue
            ranges.append((start, end))
        ranges.sort()
        if any(ranges[position][0] < ranges[position - 1][1] for position in range(1, len(ranges))):
            issues.append(
                ValidationIssue(
                    "overlapping_edit",
                    f"segments.{index}.edits",
                    "edits overlap and cannot be replayed deterministically",
                )
            )
        if replay_valid:
            for edit in sorted(edits, key=lambda item: int(item["start"]), reverse=True):
                start, end = int(edit["start"]), int(edit["end"])
                replay = replay[:start] + str(edit["replacement"]) + replay[end:]
            if replay != corrected:
                issues.append(
                    ValidationIssue(
                        "unreplayable_edit",
                        f"segments.{index}.corrected_text",
                        "edits do not reproduce corrected_text",
                    )
                )
        else:
            issues.append(
                ValidationIssue(
                    "unreplayable_edit",
                    f"segments.{index}.edits",
                    "an edit does not match the immutable raw text",
                )
            )
        if _number_multiset(raw) != _number_multiset(corrected):
            issues.append(
                ValidationIssue(
                    "unsupported_numeric_correction",
                    f"segments.{index}.corrected_text",
                    "numeric tokens cannot be changed without separate evidence",
                )
            )
    if seen != set(raw_by_ref):
        issues.append(
            ValidationIssue(
                "segment_coverage",
                "segments",
                "output must cover every input segment exactly once",
            )
        )


def _validate_segment_coverage(
    output: dict[str, Any],
    envelope: PromptEnvelope,
    issues: list[ValidationIssue],
) -> None:
    expected = {
        str(item.get("segment_ref"))
        for item in envelope.payload.get("segments", [])
        if isinstance(item, dict) and isinstance(item.get("segment_ref"), str)
    }
    raw_labels = output.get("labels")
    labels = raw_labels if isinstance(raw_labels, list) else []
    actual = {str(item.get("segment_ref")) for item in labels if isinstance(item, dict)}
    if expected != actual or len(actual) != len(labels):
        issues.append(
            ValidationIssue(
                "segment_coverage",
                "labels",
                "each input segment must be labelled exactly once",
            )
        )


def _validate_final_timeline(
    output: dict[str, Any],
    envelope: PromptEnvelope,
    issues: list[ValidationIssue],
) -> None:
    entries = output.get("entries")
    if not isinstance(entries, list):
        issues.append(ValidationIssue("final_timeline", "entries", "最终时间轴缺少有序闭合的引用"))
        return
    refs = [
        ref
        for entry in entries
        if isinstance(entry, dict)
        for ref in entry.get("anchor_refs", [])
        if isinstance(ref, str)
    ]
    if refs != [anchor.ref for anchor in envelope.anchors] or any(
        not isinstance(entry, dict) or entry.get("state") != "closed" for entry in entries
    ):
        issues.append(ValidationIssue("final_timeline", "entries", "最终时间轴缺少有序闭合的引用"))
        return
    by_ref = {anchor.ref: anchor for anchor in envelope.anchors}
    for index, entry in enumerate(entries):
        cited = [by_ref[ref] for ref in entry["anchor_refs"]]
        if any(
            isinstance(left.location.get("end_ms"), int)
            and isinstance(right.location.get("start_ms"), int)
            and left.location["end_ms"] < right.location["start_ms"]
            for left, right in pairwise(cited)
        ):
            issues.append(
                ValidationIssue(
                    "final_timeline",
                    f"entries.{index}.anchor_refs",
                    "主题不能跨越缺失区间",
                )
            )


def _validate_reading_layout(
    output: dict[str, Any],
    envelope: PromptEnvelope,
    issues: list[ValidationIssue],
) -> None:
    """让 PT-026 的断点约束进入既有修复轮次，而不是在调用结束后才失败。"""
    raw_candidates = envelope.payload.get("candidates")
    if not isinstance(raw_candidates, list):
        return
    candidates = [item for item in raw_candidates if isinstance(item, dict)]
    refs = [item.get("boundary_ref") for item in candidates]
    if any(not isinstance(ref, str) for ref in refs):
        return
    order = {ref: index for index, ref in enumerate(refs)}
    selected: dict[str, set[str]] = {}
    for key in ("sentence_end_refs", "paragraph_end_refs"):
        raw = output.get(key, [])
        if not isinstance(raw, list) or any(not isinstance(ref, str) for ref in raw):
            continue
        chosen = set(raw)
        selected[key] = chosen
        if len(chosen) != len(raw) or any(ref not in order for ref in raw):
            issues.append(
                ValidationIssue(
                    "invalid_boundary",
                    key,
                    "断点必须来自宿主提供的候选且不得重复",
                )
            )
            continue
        if raw != sorted(raw, key=order.__getitem__):
            issues.append(
                ValidationIssue(
                    "boundary_order",
                    key,
                    "断点必须按候选原始顺序返回",
                )
            )
    sentence = selected.get("sentence_end_refs")
    paragraph = selected.get("paragraph_end_refs")
    if sentence is not None and paragraph is not None:
        allowed = {
            ref
            for item in candidates
            if item.get("kind") == "terminal" or item.get("required") is True
            if isinstance((ref := item.get("boundary_ref")), str)
        }
        if not sentence <= allowed:
            issues.append(
                ValidationIssue(
                    "complete_sentence_boundary",
                    "sentence_end_refs",
                    "完整句子只能在句末标点或不可跨越的中断边界结束",
                )
            )
        if not paragraph <= sentence:
            issues.append(
                ValidationIssue(
                    "paragraph_not_sentence_end",
                    "paragraph_end_refs",
                    "段落只能在完整句子的断点结束",
                )
            )
        required = {
            ref
            for item in candidates
            if item.get("required") is True
            if isinstance((ref := item.get("boundary_ref")), str)
        }
        if not required <= paragraph:
            issues.append(
                ValidationIssue(
                    "missing_required_boundary",
                    "paragraph_end_refs",
                    "不可跨越宿主标记为必需的原始分片边界",
                )
            )


def _validate_timeline_delta(
    output: dict[str, Any],
    context: SemanticContext,
    issues: list[ValidationIssue],
) -> None:
    supplied = output.get("base_version_ref")
    expected = context.base_version_ref
    if supplied != expected:
        issues.append(
            ValidationIssue(
                code="stale_base",
                path="base_version_ref",
                message=f"expected frozen base {expected}, received {supplied}",
            )
        )
    allowed = context.envelope.payload.get("allowed_operations", [])
    expected_refs = {anchor.ref for anchor in context.envelope.anchors}
    if context.envelope.payload.get("window_output_policy") == SINGLE_LIVE_WINDOW_POLICY:
        operations = output.get("operations", [])
        single = (
            isinstance(operations, list)
            and len(operations) == 1
            and isinstance(operations[0], dict)
            and operations[0].get("op") == "APPEND"
        )
        if not single:
            issues.append(
                ValidationIssue(
                    "window_single_append",
                    "operations",
                    "每个实时窗口只能生成一个 APPEND 总结单元",
                )
            )
        elif not isinstance(operations[0].get("entry"), dict) or (
            operations[0]["entry"].get("state") != "closed"
        ):
            issues.append(
                ValidationIssue(
                    "window_closed_entry",
                    "operations.0.entry.state",
                    "实时窗口总结必须作为已闭合单元发布",
                )
            )
    cited: list[str] = []
    for index, operation in enumerate(output.get("operations", [])):
        if not isinstance(operation, dict):
            continue
        kind = operation.get("op")
        if not isinstance(allowed, list) or kind not in allowed:
            issues.append(
                ValidationIssue(
                    "timeline_operation",
                    f"operations.{index}.op",
                    "当前窗口不允许该时间轴操作",
                )
            )
        refs: Any = []
        if kind in {"APPEND", "UPDATE", "MERGE"}:
            entry = operation.get("entry")
            refs = entry.get("anchor_refs", []) if isinstance(entry, dict) else []
        elif kind == "EXTEND":
            refs = operation.get("anchor_refs", [])
        elif kind == "SPLIT":
            entries = operation.get("entries", [])
            refs = [
                ref
                for entry in entries
                if isinstance(entry, dict)
                for ref in entry.get("anchor_refs", [])
            ]
        if isinstance(refs, list):
            cited.extend(ref for ref in refs if isinstance(ref, str) and ref in expected_refs)
    if set(cited) != expected_refs or len(cited) != len(expected_refs):
        issues.append(
            ValidationIssue(
                "delta_coverage",
                "operations",
                "每条新增锚点必须在允许的操作中完整且仅引用一次",
            )
        )


def _validate_verification(
    output: dict[str, Any],
    context: SemanticContext,
    issues: list[ValidationIssue],
) -> None:
    verdict = output.get("verdict")
    supporting = output.get("supporting_evidence_refs", [])
    opposing = output.get("opposing_evidence_refs", [])
    if verdict in {"confirmed", "contradicted"} and not (supporting or opposing):
        issues.append(
            ValidationIssue(
                code="verification_without_evidence",
                path="verdict",
                message="confirmed or contradicted requires direct evidence",
            )
        )
    evidence = {item.ref: item for item in context.envelope.evidence}
    knowledge_cutoff = context.envelope.knowledge_cutoff or context.envelope.as_of
    for key in ("supporting_evidence_refs", "opposing_evidence_refs"):
        raw_refs = output.get(key, [])
        if not isinstance(raw_refs, list):
            continue
        for ref in raw_refs:
            item = evidence.get(str(ref))
            if item is None:
                continue
            published = item.metadata.get("published_at")
            if isinstance(published, str):
                parsed = _parse_datetime(published)
                if parsed is not None and parsed > knowledge_cutoff:
                    issues.append(
                        ValidationIssue(
                            code="future_evidence",
                            path=key,
                            message="evidence was published after the knowledge cutoff",
                        )
                    )


def _validate_prediction_review(
    output: dict[str, Any],
    context: SemanticContext,
    issues: list[ValidationIssue],
) -> None:
    if (
        context.program_outcome is not None
        and output.get("suggested_outcome") != context.program_outcome
    ):
        issues.append(
            ValidationIssue(
                code="calculation_conflict",
                path="suggested_outcome",
                message="model outcome conflicts with the deterministic program outcome",
            )
        )


def _validate_report_evidence(
    output: dict[str, Any],
    issues: list[ValidationIssue],
) -> None:
    sections = output.get("sections", [])
    if not isinstance(sections, list):
        return
    for index, section in enumerate(sections):
        if not isinstance(section, dict):
            continue
        kind = section.get("kind")
        if kind == "creator_statement" and not section.get("anchor_refs"):
            issues.append(
                ValidationIssue(
                    code="missing_anchor",
                    path=f"sections.{index}.anchor_refs",
                    message="creator statement requires an original anchor",
                )
            )
        if kind == "verified_fact" and not section.get("evidence_refs"):
            issues.append(
                ValidationIssue(
                    code="missing_evidence",
                    path=f"sections.{index}.evidence_refs",
                    message="verified fact requires evidence",
                )
            )


def _validate_summary_numbers(
    output: dict[str, Any], envelope: PromptEnvelope, issues: list[ValidationIssue]
) -> None:
    """本轮短引用对照冻结采用稿，原始识别、提纲及其他段落都不能补作依据。"""
    payload = envelope.payload
    if not compact_summary_refs(payload) or "final_transcript" not in payload:
        return
    rows = payload["final_transcript"]
    refs = {anchor.ref for anchor in envelope.anchors}
    sources = (
        {
            row["ref"]: numbers(row["text"])
            for row in rows
            if isinstance(row, dict)
            and isinstance(row.get("ref"), str)
            and isinstance(row.get("text"), str)
        }
        if isinstance(rows, list)
        else {}
    )
    if (
        not isinstance(rows, list)
        or len(sources) != len(rows)
        or len(refs) != len(envelope.anchors)
        or sources.keys() != refs
    ):
        issues.append(
            ValidationIssue("summary_sources", "final_transcript", "采用稿引用不完整或重复")
        )
        return
    for path in unsupported_fields(output, sources):
        issues.append(
            ValidationIssue(
                "summary_number",
                path,
                "数字或单位与本段引用的采用稿不符。核对直接依据，无法核实则省略该数值，禁止借用其他主体的数字。",
            )
        )


def _validate_live_summary(
    output: dict[str, Any],
    envelope: PromptEnvelope,
    issues: list[ValidationIssue],
) -> None:
    """在模型运行内执行总结领域校验，使既有结构化修复轮次可以纠正输出。"""
    sections = output.get("sections", [])
    cited: set[str] = set()
    for index, section in enumerate(sections):
        if not isinstance(section, dict):
            continue
        refs = section.get("anchor_refs", [])
        if section.get("kind") != "creator_statement" or section.get("evidence_refs"):
            issues.append(
                ValidationIssue(
                    "transcript_only",
                    f"sections.{index}",
                    "逐字稿仅支持有原文依据的博主陈述，且 evidence_refs 必须为空",
                )
            )
        if not isinstance(refs, list) or not refs:
            issues.append(
                ValidationIssue(
                    "missing_anchor",
                    f"sections.{index}.anchor_refs",
                    "每个总结小节至少引用一条原文",
                )
            )
        elif all(isinstance(ref, str) for ref in refs):
            cited.update(refs)
    if output.get("brief_evidence_refs") or not output.get("brief_anchor_refs"):
        issues.append(
            ValidationIssue(
                "transcript_only",
                "brief_anchor_refs",
                "整场摘要必须回引逐字稿，brief_evidence_refs 必须为空",
            )
        )
    if not sections:
        issues.append(ValidationIssue("summary_sections", "sections", "整场总结至少包含一个主题"))
    if full_chapter_page(envelope.payload):
        if (
            not str(output.get("title", "")).strip()
            or not str(output.get("brief", "")).strip()
            or any(
                not str(section.get("heading", "")).strip()
                or not str(section.get("text", "")).strip()
                for section in sections
                if isinstance(section, dict)
            )
        ):
            issues.append(ValidationIssue("blank_chapter", "sections", "分章正文和标题不能为空"))
        missing = [anchor.ref for anchor in envelope.anchors if anchor.ref not in cited]
        if missing:
            # 一页最多 500 个短编号，唯一一次修复需要拿到全部遗漏项。旧长引用
            # 保持限长，且不把正文或来自模型的任意内容插入修复消息。
            short_refs = all(re.fullmatch(r"s[1-9]\d{0,2}", ref) for ref in missing)
            refs = missing[:500] if short_refs else missing[:50]
            issues.insert(
                0,
                ValidationIssue(
                    "uncited_chapter_anchors",
                    "sections",
                    f"分章缺少 {len(missing)} 条原文引用：{', '.join(refs)}。"
                    f"sections[].anchor_refs 的并集须覆盖本页全部 {len(envelope.anchors)} 条原文。"
                    "保留已有的有效引用，逐条核对遗漏原文，补到直接对应的小节。"
                    "没有对应小节时另写小节，每节最多 50 条引用。仅在摘要中引用不算覆盖。",
                ),
            )
            # 全页清单已精确列出缺项，避免再拼接数百条重复的主题错误。
            return
    edition = envelope.payload.get("edition")
    if edition == "概览":
        edition = "综述"
    timeline = envelope.payload.get("timeline", [])
    if not isinstance(timeline, list):
        return
    if (
        edition == "综述"
        and not issues
        and missing_focus(envelope.payload, output["brief_anchor_refs"], cited)
    ):
        issues.append(
            ValidationIssue(
                "summary_focus",
                "brief_anchor_refs/sections",
                "摘要或正文完全漏引核对主题。重读核对组原句及上下文，分别在摘要和正文中"
                "写出有依据的主要判断并直接引用，不能只给闲聊或免责声明追加无关引用。",
            )
        )
    if edition is None:
        for index, entry in enumerate(timeline):
            if not isinstance(entry, dict):
                continue
            refs = entry.get("anchor_refs", [])
            if isinstance(refs, list) and not cited.intersection(
                ref for ref in refs if isinstance(ref, str)
            ):
                issues.append(
                    ValidationIssue(
                        "uncited_timeline",
                        f"timeline.{index}",
                        "存在未回查的主题，sections 必须覆盖每条 timeline 至少一个锚点",
                    )
                )
        return

    if edition not in ("综述", "补充", "详述"):
        issues.append(ValidationIssue("summary_phase", "edition", "总结阶段无效"))
        return
    title = str(output.get("title", "")).strip()
    banned = edition_sources(envelope.payload)
    banned.update(anchor.text.strip() for anchor in envelope.anchors)
    headings = {
        str(entry.get("heading", "")).strip() for entry in timeline if isinstance(entry, dict)
    }
    if title in {"", "整场总结", "总结标题", "直播总结", "整场总结 · 分章汇编"} or str(
        output.get("brief", "")
    ).startswith("本场依次谈到"):
        issues.append(ValidationIssue("summary_title", "title", "缺少主题归纳"))
    seen: set[str] = set()
    kinds: set[str] = set()
    for index, section in enumerate(sections):
        if not isinstance(section, dict):
            continue
        parts = [
            part.strip() for part in str(section.get("heading", "")).replace("|", "｜").split("｜")
        ]
        text = str(section.get("text", "")).strip()
        invalid = (
            not all(parts)
            or not text
            or text in seen
            or parts[-1] in headings
            or text in banned
            or "逐字稿摘录" in text
            or (
                edition == "综述"
                and (len(parts) != 2 or parts[0] not in {"结论", "专题", "要点", "回应"})
            )
            or (edition == "补充" and (len(parts) != 2 or parts[0] not in {"要点", "回应"}))
            or (edition == "详述" and (len(parts) != 3 or parts[0] != "详述"))
        )
        if invalid:
            issues.append(
                ValidationIssue(
                    "summary_edition",
                    f"sections.{index}",
                    "专题格式错误或直接复述时间轴",
                )
            )
        else:
            kinds.add(parts[0])
        seen.add(text)
    if edition == "综述" and not {"结论", "专题"} <= kinds:
        issues.append(ValidationIssue("summary_edition", "sections", "综述缺少核心结论或专题"))


def _validate_partial_report(
    output: dict[str, Any],
    issues: list[ValidationIssue],
) -> None:
    """部分报告必须保留原文依据，并明确它不是已完成的整场报告。"""

    _validate_report_evidence(output, issues)
    brief_refs = output.get("brief_anchor_refs")
    if not isinstance(brief_refs, list) or not brief_refs:
        issues.append(
            ValidationIssue("missing_anchor", "brief_anchor_refs", "部分报告摘要必须回引原文")
        )
    if output.get("brief_evidence_refs"):
        issues.append(
            ValidationIssue(
                "transcript_only", "brief_evidence_refs", "部分报告摘要的证据引用必须为空"
            )
        )
    sections = output.get("sections")
    if not isinstance(sections, list) or not sections:
        issues.append(
            ValidationIssue("partial_sections", "sections", "部分报告至少保留一个已取得的小节")
        )
    limitations = output.get("limitations")
    if not isinstance(limitations, list) or not limitations:
        issues.append(
            ValidationIssue(
                "partial_limitations", "limitations", "部分报告必须说明覆盖范围或尚缺内容"
            )
        )


def _validate_answer_evidence(
    output: dict[str, Any],
    issues: list[ValidationIssue],
) -> None:
    _validate_report_evidence(output, issues)


def _validate_tool_plan(
    output: dict[str, Any],
    envelope: PromptEnvelope,
    approvals: ApprovalSet,
    tools: ToolRegistry,
    issues: list[ValidationIssue],
    *,
    schema_path: str,
) -> None:
    del schema_path
    steps = output.get("steps", [])
    if not isinstance(steps, list):
        return
    keys: set[str] = set()
    dependencies: dict[str, list[str]] = {}
    context = ToolRunContext(
        agent_run_id=uuid.uuid4(),
        tool_call_id=uuid.uuid4(),
        mode=envelope.mode,
        approvals=approvals,
        anchor_refs=frozenset(anchor.ref for anchor in envelope.anchors),
        evidence_refs=frozenset(item.ref for item in envelope.evidence),
        entity_refs=frozenset(item.ref for item in envelope.entities),
    )
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        local_key = str(step.get("local_key"))
        if local_key in keys:
            issues.append(
                ValidationIssue(
                    "duplicate_local_key",
                    f"steps.{index}.local_key",
                    "plan local_key must be unique",
                )
            )
        keys.add(local_key)
        dependencies[local_key] = [str(item) for item in step.get("depends_on", [])]
        name = str(step.get("tool_name"))
        arguments = step.get("arguments")
        try:
            tools.authorize(
                name=name,
                arguments=arguments if isinstance(arguments, dict) else {},
                context=context,
                budget_available=True,
                planning_only=True,
            )
        except Exception as error:
            issues.append(
                ValidationIssue(
                    code="invalid_tool_plan",
                    path=f"steps.{index}",
                    message=str(error),
                )
            )
    for local_key, deps in dependencies.items():
        for dependency in deps:
            if dependency not in keys:
                issues.append(
                    ValidationIssue(
                        "unknown_dependency",
                        f"steps.{local_key}.depends_on",
                        f"unknown local_key {dependency}",
                    )
                )
    if _dependency_cycle(dependencies):
        issues.append(
            ValidationIssue(
                "dependency_cycle",
                "steps",
                "tool plan dependencies must be acyclic",
            )
        )


def _dependency_cycle(dependencies: dict[str, list[str]]) -> bool:
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        for dependency in dependencies.get(node, []):
            if dependency in dependencies and visit(dependency):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    return any(visit(node) for node in dependencies)


def _collect_string_values(value: Any, *, key_hint: str = "") -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [
            item for child in value for item in _collect_string_values(child, key_hint=key_hint)
        ]
    if isinstance(value, dict):
        values: list[str] = []
        for key, child in value.items():
            if key.endswith("_ref") or key.endswith("_refs"):
                values.extend(_collect_string_values(child, key_hint=key))
        return values
    return []


def _parse_datetime(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _normalize_number(value: str) -> str:
    try:
        number = Decimal(value)
    except InvalidOperation:
        return value
    if not number.is_finite():
        return value
    return format(number.normalize(), "f")


def _normalize_numeric_text(value: str) -> str:
    return value.replace(",", "")


def _number_multiset(value: str) -> list[str]:
    return sorted(_normalize_number(item) for item in _NUMBER_PATTERN.findall(value))


__all__ = [
    "ChapterOmission",
    "OutputValidator",
    "SemanticContext",
    "ValidationIssue",
]
