"""Versioned reading boundaries over the immutable ASR/correction fragments.

Offsets are Unicode code-point offsets into the displayed version, and the
model only selects host-issued boundaries. Audio times are never model output.
"""

import re
from itertools import pairwise
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, model_validator

from finintel.ai.resources import canonical_sha256

WINDOW_SIZE = 6
SCHEMA_VERSION = "transcript-reading.v1"
_TERMINAL = re.compile(r"[。！？!?]+(?:[”’」』）)】])?|(?<!\d)\.(?!\d)|\n+")
_OPTIONAL = re.compile(r"[，,；;：:、]+")


class SourceLine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    id: UUID
    part_no: int
    sequence_no: int
    start_ms: int
    end_ms: int
    precision: str
    raw_version_id: UUID
    corrected_version_id: UUID | None
    anchor_id: UUID
    text: str

    @property
    def version_id(self) -> UUID:
        return self.corrected_version_id or self.raw_version_id


ReadingSource = Literal["model", "deterministic", "settled_fallback", "simulated", "unknown"]


class ReadingBreaks(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    layout_version_id: UUID
    sentence_ends: list[int]
    paragraph_ends: list[int]
    simulated: bool
    source: ReadingSource = "unknown"

    @model_validator(mode="after")
    def validate_offsets(self) -> "ReadingBreaks":
        if (
            self.sentence_ends != sorted(set(self.sentence_ends))
            or self.paragraph_ends != sorted(set(self.paragraph_ends))
            or any(offset <= 0 for offset in self.sentence_ends)
            or not set(self.paragraph_ends) <= set(self.sentence_ends)
        ):
            raise ValueError("阅读段落断点不合法")
        return self


class Candidate(BaseModel):
    model_config = ConfigDict(frozen=True)
    boundary_ref: str
    segment_id: UUID
    offset: int = Field(gt=0)
    kind: str
    required: bool = False


def document_id(content_id: UUID, part_no: int, window: int) -> UUID:
    return uuid5(NAMESPACE_URL, f"finintel:transcript-reading:{content_id}:{part_no}:{window}")


def target_lines(lines: tuple[SourceLine, ...], window: int) -> tuple[SourceLine, ...]:
    return tuple(line for line in lines if line.sequence_no // WINDOW_SIZE == window)


def input_digest(lines: tuple[SourceLine, ...]) -> str:
    return canonical_sha256([line.model_dump(mode="json") for line in lines])


def adjacent(left: SourceLine, right: SourceLine) -> bool:
    return (
        left.part_no == right.part_no
        and right.sequence_no == left.sequence_no + 1
        and left.end_ms <= right.start_ms
    )


def complete_sentence_end(candidate: Candidate) -> bool:
    """只有真实句末或不可跨越的中断边界能结束完整句子。"""
    return candidate.required or candidate.kind == "terminal"


def complete_sentence_offsets(options: tuple[Candidate, ...]) -> dict[UUID, set[int]]:
    allowed: dict[UUID, set[int]] = {}
    for candidate in options:
        if complete_sentence_end(candidate):
            allowed.setdefault(candidate.segment_id, set()).add(candidate.offset)
    return allowed


type AudioBoundaries = frozenset[tuple[int, int]]


def window_boundaries(
    lines: tuple[SourceLine, ...], boundaries: AudioBoundaries | None
) -> tuple[int, ...]:
    """仅冻结本窗及左右邻文间已核实的额外中断。空片、跳号等仍由原有规则处理。"""
    if not boundaries:
        return ()
    return tuple(
        a.sequence_no
        for a, b in pairwise(lines)
        if (a.part_no, a.sequence_no) in boundaries
        and adjacent(a, b)
        and a.end_ms < b.start_ms
        and a.text.strip()
        and b.text.strip()
    )


def candidates(
    lines: tuple[SourceLine, ...], window: int, audio_gap_after: tuple[int, ...] = ()
) -> tuple[Candidate, ...]:
    result = []
    for index, line in enumerate(lines):
        if line.sequence_no // WINDOW_SIZE != window or not line.text.strip():
            continue
        next_line = lines[index + 1] if index + 1 < len(lines) else None
        offsets = {match.end(): "terminal" for match in _TERMINAL.finditer(line.text)}
        for match in _OPTIONAL.finditer(line.text):
            offsets.setdefault(match.end(), "clause")
        offsets.setdefault(len(line.text), "fragment")
        for offset, kind in sorted(offsets.items()):
            required = offset == len(line.text) and (
                next_line is None
                or not adjacent(line, next_line)
                or not next_line.text.strip()
                or line.sequence_no in audio_gap_after
            )
            result.append(
                Candidate(
                    boundary_ref=f"s{line.sequence_no}:{offset}",
                    segment_id=line.id,
                    offset=offset,
                    kind=kind,
                    required=required,
                )
            )
    return tuple(result)


class BoundarySelection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sentence_end_refs: list[str]
    paragraph_end_refs: list[str]


def needs_semantic_selection(options: tuple[Candidate, ...]) -> bool:
    """没有可选句末时，只有一种合法结果（包括跨窗续句的空断点）。"""
    return any(complete_sentence_end(option) and not option.required for option in options)


def system_selection(options: tuple[Candidate, ...]) -> BoundarySelection:
    """系统排版只保留原稿句末和必选中断，不推断语义段落。"""
    return BoundarySelection(
        sentence_end_refs=[c.boundary_ref for c in options if complete_sentence_end(c)],
        paragraph_end_refs=[c.boundary_ref for c in options if c.required],
    )


def compile_selection(
    options: tuple[Candidate, ...],
    selection: BoundarySelection,
) -> dict[str, dict[str, list[int]]]:
    refs = {candidate.boundary_ref: i for i, candidate in enumerate(options)}
    sentence = selection.sentence_end_refs
    paragraph = selection.paragraph_end_refs
    for chosen in (sentence, paragraph):
        if any(ref not in refs for ref in chosen) or len(set(chosen)) != len(chosen):
            raise ValueError("模型返回未知或重复断点")
        if chosen != sorted(chosen, key=refs.__getitem__):
            raise ValueError("模型返回断点顺序错误")
    allowed = {candidate.boundary_ref for candidate in options if complete_sentence_end(candidate)}
    if any(ref not in allowed for ref in sentence):
        raise ValueError("句子只能在句末标点或不可跨越的中断边界结束")
    if not set(paragraph) <= set(sentence):
        raise ValueError("段落必须结束在完整句子处")
    required = {candidate.boundary_ref for candidate in options if candidate.required}
    if not required <= set(paragraph):
        raise ValueError("不可跨越中断的原始分片边界")
    result: dict[str, dict[str, list[int]]] = {}
    for candidate in options:
        row = result.setdefault(
            str(candidate.segment_id), {"sentence_ends": [], "paragraph_ends": []}
        )
        if candidate.boundary_ref in sentence:
            row["sentence_ends"].append(candidate.offset)
        if candidate.boundary_ref in paragraph:
            row["paragraph_ends"].append(candidate.offset)
    return result


def fixture_selection(options: tuple[Candidate, ...]) -> BoundarySelection:
    """Deterministic sample for Fake only; it does not claim semantic AI quality."""
    sentence, paragraph = [], []
    last_paragraph_sequence: int | None = None
    for candidate in options:
        if candidate.kind == "terminal" or candidate.required:
            sentence.append(candidate.boundary_ref)
            seq = int(candidate.boundary_ref.split(":", 1)[0][1:])
            if last_paragraph_sequence is None:
                last_paragraph_sequence = seq
            if candidate.required or seq - last_paragraph_sequence >= 2:
                paragraph.append(candidate.boundary_ref)
                last_paragraph_sequence = seq
    return BoundarySelection(sentence_end_refs=sentence, paragraph_end_refs=paragraph)
