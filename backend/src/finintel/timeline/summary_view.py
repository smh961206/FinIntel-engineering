"""整场总结的冻结读取投影。引用、回放位置均来自本场登记证据。"""

import re
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from finintel.ai.resources import canonical_sha256
from finintel.summary_phases import LOCAL_ASSEMBLY_NOTE as LOCAL_ASSEMBLY_NOTE
from finintel.summary_phases import LOCAL_CHAPTER_NOTE as LOCAL_CHAPTER_NOTE

from .coverage import Coverage, Line, Missing
from .transcript_final import ReplayReport


class SummaryBlock(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    heading: str
    text: str
    anchor_ids: tuple[UUID, ...]


class LiveTranscriptSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    session_id: UUID
    content_id: UUID
    task_id: UUID | None = None
    version: str
    partial: bool
    simulated: bool = True
    title: str
    brief: SummaryBlock
    sections: tuple[SummaryBlock, ...]
    citations: tuple[Line, ...]
    gaps: tuple[Missing, ...]
    transcribed_bps: int | None
    limitations: tuple[str, ...]


_LEGACY_COVERAGE_NOTE = "部分完成，缺失范围见冻结覆盖清单。"
_COVERAGE_NOTE = "源材料存在缺口，缺失范围见冻结覆盖清单。"
_UNMATCHED = "此段含未匹配的数字，请查看下方引用。"


def _diagnostics(notes: tuple[str, ...]) -> tuple[str, ...]:
    # 只替换历史系统固定文案，保留原始快照、模型说明及其版本摘要。
    return tuple(_COVERAGE_NOTE if note == _LEGACY_COVERAGE_NOTE else note for note in notes)


def _require_body(view: LiveTranscriptSummary) -> None:
    if (
        view.simulated
        or not view.version.strip()
        or not view.title.strip()
        or not view.sections
        or all(section.text.strip() == _UNMATCHED for section in view.sections)
        or any(
            not block.heading.strip() or not block.text.strip() or not block.anchor_ids
            for block in (view.brief, *view.sections)
        )
    ):
        raise ValueError("整场总结缺少可阅读的正文或有效引用")
    if any(
        gap.start_ms < 0 or (gap.end_ms is not None and gap.end_ms <= gap.start_ms)
        for gap in view.gaps
    ):
        raise ValueError("整场总结缺口区间无效")


def require_readable(view: LiveTranscriptSummary) -> None:
    """正式交付须有可阅读正文和可回查的原文。材料覆盖率和生成方式不参与判定。"""
    _require_body(view)
    refs = {
        line.anchor_id
        for line in view.citations
        if line.text.strip() and line.raw_text.strip() and 0 <= line.start_ms < line.end_ms
    }
    if len(refs) != len(view.citations) or any(
        not refs.issuperset(block.anchor_ids) for block in (view.brief, *view.sections)
    ):
        raise ValueError("整场总结缺少有效引用")


def _check_rate(raw: object) -> None:
    # JSON 的布尔值和数字字符串不能经类型转换后成为正式覆盖凭据。
    if raw is not None and (type(raw) is not int or not 0 <= raw <= 10000):
        raise ValueError("整场总结转写覆盖率无效")


def published_summary(payload: dict[str, object]) -> LiveTranscriptSummary:
    """从冻结报告版本读取正文投影，并附上同版本的发布任务。"""
    raw = payload.get("view")
    if not isinstance(raw, dict):
        raise ValueError("总结版本缺少读取投影")
    if raw.get("simulated") is not False:
        raise ValueError("总结版本缺少正式发布凭据")
    _check_rate(raw.get("transcribed_bps"))
    view = LiveTranscriptSummary.model_validate({**raw, "task_id": payload.get("task_id")})
    # 通知只取这两个字段。旧轻量投影可省去引用原文，完整报告丢失覆盖快照不能降级。
    compact = payload.keys() <= {"view", "task_id"}
    if compact and not view.citations:
        _require_body(view)
    else:
        require_readable(view)
    if not compact:
        if payload.get("simulated") is not False:
            raise ValueError("总结版本缺少正式发布凭据")
        snapshot = payload.get("coverage")
        if not isinstance(snapshot, dict):
            raise ValueError("总结版本缺少冻结逐字稿")
        _check_rate(snapshot.get("transcribed_bps"))
        coverage = Coverage.model_validate(snapshot)
        # 两份比例可能同时损坏。沿用冻结时的整数计算，开放尾缺口时分母未知。
        duration = coverage.duration_ms
        if coverage.transcribed_ms < 0 or (
            duration is not None and (duration <= 0 or coverage.transcribed_ms > duration)
        ):
            raise ValueError("冻结逐字稿时长无效")
        expected = coverage.transcribed_ms * 10000 // duration if duration else None
        lines = {line.anchor_id: line for line in coverage.lines}
        if (
            coverage.session_id != view.session_id
            or coverage.content_id != view.content_id
            or coverage.gaps != view.gaps
            or coverage.transcribed_bps != expected
            or coverage.transcribed_bps != view.transcribed_bps
            or len(lines) != len(coverage.lines)
            or any(lines.get(line.anchor_id) != line for line in view.citations)
        ):
            raise ValueError("总结引用与冻结逐字稿不匹配")
    return view.model_copy(update={"limitations": _diagnostics(view.limitations)})


# 比较原文中的完整数值和单位，避免把 15% 的尾数当成 5%。
_NUMBER = re.compile(r"[+-]?\d+(?:[.,]\d+)*(?:月\d+日?|%|％|亿元|万元|元|亿|万|年|日|点)?")
_INDEX_NAME = re.compile(r"(?:沪深|中证|上证|深证|科创|创业板|北证)\s*\d{2,4}")


def numbers(text: str) -> set[str]:
    # 沪深300、中证1000等是指数名称的一部分，不是金额、日期或涨跌数值。
    normalized = _INDEX_NAME.sub("", text.replace("％", "%"))
    return set(_NUMBER.findall(normalized))


ASSEMBLY_NOTE = "整场综合输出截断，按已校验分章汇编，未再次调用模型。"
PROJECTION = "topic-brief-v3"


def partial_summary(result: ReplayReport) -> bool:
    """保留历史阅读投影的材料及来源诊断，不能据此推断任务状态。"""
    return result.coverage.partial or any(
        note in result.limitations for note in (LOCAL_CHAPTER_NOTE, LOCAL_ASSEMBLY_NOTE)
    )


def summary_view(
    result: ReplayReport, *, session_id: UUID, content_id: UUID
) -> LiveTranscriptSummary:
    coverage = result.coverage
    if (session_id, content_id) != (coverage.session_id, coverage.content_id):
        raise ValueError("总结与场次不匹配")
    index = {str(line.anchor_id): line for line in coverage.lines}
    if len(index) != len(coverage.lines):
        raise ValueError("冻结引用重复")
    cited: set[str] = set()
    warnings = list(result.limitations)
    source_numbers = {ref: numbers(line.text) for ref, line in index.items()}

    def checked(text: str, refs: list[str], fallback: str) -> str:
        supported = set().union(*(source_numbers[ref] for ref in refs))
        if numbers(text) - supported:
            warnings.append(
                "部分数字或单位无法在对应引用中逐字匹配，已隐藏相关内容，请展开原文核对。"
            )
            # 仅保留完整且数字可回查的句子，不能删除单位或改写原始数值。
            safe = [
                sentence.strip()
                for sentence in re.split(r"(?<=[。！？])", text)
                if sentence.strip() and not numbers(sentence) - supported
            ]
            return " ".join(safe) or fallback
        return text

    def block(heading: str, text: str, refs: list[str]) -> SummaryBlock:
        if not refs or not set(refs).issubset(index):
            raise ValueError("总结包含未登记的引用")
        cited.update(refs)
        ids = sorted(dict.fromkeys(refs), key=lambda ref: index[ref].start_ms)
        return SummaryBlock(
            heading=checked(heading, refs, "待核对主题"),
            text=checked(text, refs, _UNMATCHED),
            anchor_ids=tuple(index[k].anchor_id for k in ids),
        )

    data = result.report
    assembled = ASSEMBLY_NOTE in data["limitations"] and bool(result.timeline)
    kinds = {
        s["heading"].replace("|", "｜").split("｜", 1)[0].strip()
        for s in data["sections"]
        if "｜" in s["heading"] or "|" in s["heading"]
    }
    if {"结论", "详述"} <= kinds:
        # 继承已复核分章的来源，仅用于版本追溯，不扩大具体结论的引用。
        for chapter in result.chapters:
            refs = set(chapter["brief_anchor_refs"])
            for part in chapter["sections"]:
                refs.update(part["anchor_refs"])
            if not refs.issubset(index):
                raise ValueError("分章来源不属于冻结逐字稿")
            cited.update(refs)
        brief = block("主题摘要", data["brief"], data["brief_anchor_refs"])
        sections = tuple(
            block(s["heading"].replace("|", "｜"), s["text"], s["anchor_refs"])
            for s in data["sections"]
        )
        if any(b.text == _UNMATCHED or b.heading == "待核对主题" for b in (brief, *sections)):
            raise ValueError("专题数字或标题缺少依据")
    elif assembled:
        chapter_notes = {note for ch in result.chapters for note in ch["limitations"]}
        warnings = [w for w in warnings if w not in chapter_notes or w in data["limitations"]]
        topics = []
        for entry in result.timeline:
            refs = entry["anchor_refs"]
            topic = block(entry["heading"], entry["summary"], refs)
            if topic.text == _UNMATCHED:
                # 分章只能回填到原始引用完全落在本主题的条目，逐节独立复核。
                parts = [
                    checked(section["text"], section["anchor_refs"], "")
                    for chapter in result.chapters
                    for section in chapter["sections"]
                    if section["anchor_refs"] and set(section["anchor_refs"]).issubset(refs)
                ]
                detail = " ".join(dict.fromkeys(filter(None, parts)))
                topic = topic.model_copy(
                    update={"text": detail or "逐字稿摘录 · " + index[refs[0]].text}
                )
            topics.append(topic)
        sections = tuple(topics)
        brief = SummaryBlock(
            heading="核心摘要",
            text="本场依次谈到" + "、".join(t.heading for t in topics) + "。",
            anchor_ids=tuple(dict.fromkeys(a for topic in topics for a in topic.anchor_ids)),
        )
    else:
        # 详述失败时保留已校验概览的专题结构，分章仍作为补充保留引用，
        # 不将这些补充伪装成已生成的详述。
        overview = LOCAL_ASSEMBLY_NOTE in data["limitations"] and {"结论", "专题"} <= kinds
        brief = block(
            "主题摘要" if overview else "核心摘要", data["brief"], data["brief_anchor_refs"]
        )
        # 不把未引用章节的证据强行挂到核心摘要，另列可独立回查的分章摘要。
        supplements = tuple(
            block("分章补充 · " + ch["title"], ch["brief"], ch["brief_anchor_refs"])
            for ch in result.chapters
            if set(data["brief_anchor_refs"]).isdisjoint(ch["brief_anchor_refs"])
            and not any(
                s["text"].strip() == ch["brief"].strip()
                and set(ch["brief_anchor_refs"]).issubset(s["anchor_refs"])
                for s in ch["sections"]
            )
        )
        sections = supplements + tuple(
            block(s["heading"], s["text"], s["anchor_refs"])
            for item in (data, *result.chapters)
            for s in item["sections"]
        )
    return LiveTranscriptSummary(
        session_id=session_id,
        content_id=content_id,
        version=canonical_sha256(
            {"projection": PROJECTION, "result": result.model_dump(mode="json")}
        ),
        partial=partial_summary(result),
        title=checked(data["title"], list(cited), "直播总结"),
        brief=brief,
        sections=sections,
        citations=tuple(line for ref, line in index.items() if ref in cited),
        gaps=coverage.gaps,
        transcribed_bps=coverage.transcribed_bps,
        limitations=_diagnostics(tuple(dict.fromkeys(warnings))),
    )
