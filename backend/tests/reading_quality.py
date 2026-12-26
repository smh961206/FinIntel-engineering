"""离线比较同一批 PT-026 参考标注、基线和候选输出，不访问数据库或模型。

在 backend 目录执行 `PYTHONPATH=src .venv/bin/python tests/reading_quality.py 基线.json 候选.json`。
两份文件都是从样本 ID 到 PT-026 output 对象的映射。默认只读合成样本中含 quality
说明的记录，授权且独立标注的同格式 JSONL 可通过 --cases 指定。指标不决定是否发布。

也可使用 `--reports 报告.json --cases 标注.jsonl`。报告按相同 ID 映射到任务详情里的
context.review_detail（PromptReviewResult）。标注需包含同窗原文和邻文的有序
sample_version_ids。只检查导入的报告，不能验证来源、模型实调或实际账本。
"""

import argparse
import json
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from finintel.ai.errors import StrictJSONError
from finintel.ai.models import PromptEnvelope
from finintel.ai.prompt_review import validate_domain
from finintel.ai.service_catalog import SERVICES
from finintel.ai.strict_json import parse_strict_json, strict_dumps
from finintel.runtime.models import TaskReviewDetail, TaskReviewSide
from finintel.transcription.reading_layout import (
    WINDOW_SIZE,
    BoundarySelection,
    Candidate,
    SourceLine,
    candidates,
    compile_selection,
    input_digest,
    needs_semantic_selection,
)
from finintel.transcription.reading_layout_jobs import Window, build_reading_envelope
from reading_blind import FrozenInput, review_set
from test_ai_prompts import ROOT
from test_reading_layout import line

CASES = ROOT / "evals/ai/cases.jsonl"
CHAT_MODELS = {
    model for service in SERVICES if "chat" in service.capabilities for model in service.model_ids
}


class ReadingContext(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    segments: list[str] = Field(min_length=1)
    first_sequence: int = Field(default=0, ge=0)
    sequence_nos: list[int] | None = None
    window: int = Field(default=0, ge=0)


def reading_window(
    context: dict[str, Any],
) -> tuple[tuple[SourceLine, ...], tuple[Candidate, ...], PromptEnvelope]:
    sample = ReadingContext.model_validate(context)
    numbers = sample.sequence_nos
    if numbers is None:
        numbers = list(range(sample.first_sequence, sample.first_sequence + len(sample.segments)))
    left = sample.window * WINDOW_SIZE
    if (
        not numbers
        or ("first_sequence" in context and sample.sequence_nos is not None)
        or sorted(set(numbers)) != numbers
        or numbers[0] < max(0, left - 1)
        or numbers[-1] > left + WINDOW_SIZE
    ):
        raise ValueError("分片编号重复、乱序或超出窗口和邻文范围")
    lines = tuple(line(i, text) for i, text in zip(numbers, sample.segments, strict=True))
    options = candidates(lines, sample.window)
    if not options:
        raise ValueError("窗口没有可评测的目标正文")
    spec = Window(
        content_id=uuid4(),
        part_no=1,
        window=sample.window,
        digest=input_digest(lines),
        prompt_version_ids=(uuid4(), uuid4(), uuid4()),
    )
    return lines, options, build_reading_envelope(lines, options, spec)


def labels(path: Path = CASES) -> dict[str, dict[str, Any]]:
    selected = {}
    for row in path.read_text(encoding="utf-8").split("\n"):
        if not row.strip():
            continue
        sample = parse_strict_json(row)
        if sample["task"] != "PT-026" or not sample.get("quality"):
            continue
        key = sample["id"]
        if not isinstance(key, str) or not key.strip():
            raise ValueError("样本 ID 必须是非空字符串")
        if key in selected or sample["expected"] != "valid":
            raise ValueError("语义分段标注必须合法且样本 ID 唯一")
        selected[key] = sample
    if not selected:
        raise ValueError("没有 PT-026 标注样本")
    return selected


def score(
    references: dict[str, dict[str, Any]], outputs: dict[str, BoundarySelection]
) -> dict[str, Any]:
    """分别汇总句末和段末，必选点仅作硬校验，不参与命中、漏切或误切统计。"""
    if not references or references.keys() != outputs.keys():
        raise ValueError("预测输出须与参考标注的样本 ID 完全一致")
    checked = {key: _check_window(key, sample, outputs[key]) for key, sample in references.items()}
    return _summarize(checked, outputs)


type CheckedWindow = tuple[BoundarySelection, tuple[Candidate, ...]]


def _check_window(key: str, sample: dict[str, Any], *outputs: BoundarySelection) -> CheckedWindow:
    context = sample["context"]
    if "spec" in context:
        frozen = FrozenInput.model_validate(context)
        if key != frozen.key or sample["sample_version_ids"] != frozen.versions:
            raise ValueError("标注与冻结输入不匹配")
        _, options, envelope = frozen.rebuild()
    else:
        _, options, envelope = reading_window(context)
    reference = BoundarySelection.model_validate(sample["output"])
    for index, selection in enumerate((reference, *outputs)):
        try:
            validate_domain("PT-026", envelope, selection.model_dump())
            compile_selection(options, selection)
        except ValueError as error:
            source = "输出" if index else "标注"
            raise ValueError(f"{key} {source}断点无效，{error}") from error
    return reference, options


def _summarize(
    checked: dict[str, CheckedWindow], outputs: dict[str, BoundarySelection]
) -> dict[str, Any]:
    totals = {key: {"命中": 0, "漏切": 0, "误切": 0} for key in ("句末", "段末")}
    differences: dict[str, dict[str, dict[str, list[str]]]] = {}
    semantic = 0
    for key, (reference, options) in checked.items():
        output = outputs[key]
        semantic += int(needs_semantic_selection(options))
        required = {option.boundary_ref for option in options if option.required}
        for name, expected, actual in (
            ("句末", reference.sentence_end_refs, output.sentence_end_refs),
            ("段末", reference.paragraph_end_refs, output.paragraph_end_refs),
        ):
            missing = [ref for ref in expected if ref not in actual]
            extra = [ref for ref in actual if ref not in expected]
            totals[name]["命中"] += len((set(expected) & set(actual)) - required)
            totals[name]["漏切"] += len(missing)
            totals[name]["误切"] += len(extra)
            if missing or extra:
                differences.setdefault(key, {})[name] = {"漏切": missing, "误切": extra}
    result: dict[str, Any] = {"总窗口": len(checked), "有语义选择的窗口": semantic}
    for name, counts in totals.items():
        hits, missed, extra_count = counts["命中"], counts["漏切"], counts["误切"]
        denominator = 2 * hits + missed + extra_count
        result[name] = {**counts, "F1": 2 * hits / denominator if denominator else None}
    return {**result, "偏差": differences}


def _known_cost(side: TaskReviewSide) -> bool:
    if "cost_unknown" not in side.model_fields_set or side.cost_unknown or not side.cost_cny:
        return False
    try:
        amount = Decimal(side.cost_cny)
    except InvalidOperation:
        return False
    return amount.is_finite() and amount >= 0


def _exclude_report(
    report: TaskReviewDetail, versions: tuple[UUID, ...], run_counts: Counter[UUID]
) -> str | None:
    if report.task_code != "PT-026":
        return "评测场景不匹配"
    if report.mode != "provider":
        return "离线回放"
    if versions != report.sample_version_ids:
        return "输入版本或顺序不匹配"
    sides = (report.baseline, report.candidate)
    if not all(_known_cost(side) for side in sides):
        return "费用无法确认"
    if not report.safe_to_review or any(not s.valid or s.reason or s.output is None for s in sides):
        return "评测失败或缺少输出"
    if report.baseline.model != report.candidate.model:
        return "两侧模型不一致"
    if report.baseline.model not in CHAT_MODELS:
        return "模拟或未登记的对话模型"
    for side in sides:
        if not side.agent_run_id or not side.agent_run_id.int:
            return "缺少运行编号"
        if run_counts[side.agent_run_id] != 1:
            return "重复使用运行编号"
    return None


def compare_reports(
    references: dict[str, dict[str, Any]], reports: dict[str, Any]
) -> dict[str, Any]:
    """只对两侧均可核对的同一批窗口计分，缺失或失败的记录保留在分母中。"""
    excluded: dict[str, str] = {}
    parsed: dict[str, TaskReviewDetail] = {}
    run_counts: Counter[UUID] = Counter()
    for key, raw in reports.items():
        if key not in references:
            excluded[key] = "缺少标注"
            continue
        try:
            report = TaskReviewDetail.model_validate_json(strict_dumps(raw), strict=True)
        except (ValueError, StrictJSONError):
            excluded[key] = "报告结构无效"
            continue
        parsed[key] = report
        run_counts.update(
            s.agent_run_id for s in (report.baseline, report.candidate) if s.agent_run_id
        )

    # 同一组输入不得换个样本 ID 重复加权。相邻窗口仅共享部分邻文时仍独立评测。
    versions: dict[str, tuple[UUID, ...]] = {}
    version_ids = TypeAdapter(tuple[UUID, ...])
    for key, sample in references.items():
        try:
            ids = version_ids.validate_json(strict_dumps(sample["sample_version_ids"]), strict=True)
            if (
                not ids
                or len(ids) != len(sample["context"]["segments"])
                or any(not i.int for i in ids)
            ):
                raise ValueError("输入版本缺失")
        except (KeyError, TypeError, ValueError, StrictJSONError):
            excluded[key] = "标注输入版本不完整"
            continue
        versions[key] = ids
    counts = Counter(frozenset(ids) for ids in versions.values())
    paired: dict[str, CheckedWindow] = {}
    baseline: dict[str, BoundarySelection] = {}
    candidate: dict[str, BoundarySelection] = {}
    evidence = {}
    for key, ids in versions.items():
        if len(set(ids)) != len(ids) or counts[frozenset(ids)] > 1:
            excluded[key] = "重复输入样本"
            continue
        if key not in parsed:
            excluded.setdefault(key, "缺少评测报告")
            continue
        report = parsed[key]
        if reason := _exclude_report(report, ids, run_counts):
            excluded[key] = reason
            continue
        sample = references[key]
        try:
            left = BoundarySelection.model_validate(report.baseline.output)
            right = BoundarySelection.model_validate(report.candidate.output)
            # 单个窗口的缺口或非法断点不得阻断其他窗口，也不能只计单侧成绩。
            checked = _check_window(key, sample, left, right)
            if not needs_semantic_selection(checked[1]):
                excluded[key] = "只有必选断点"
                continue
        except (KeyError, TypeError, ValueError):
            excluded[key] = "标注、窗口或断点无效"
            continue
        baseline[key], candidate[key] = left, right
        paired[key] = checked
        evidence[key] = {
            "模型": report.baseline.model,
            "基线运行": str(report.baseline.agent_run_id),
            "候选运行": str(report.candidate.agent_run_id),
            "输入版本": list(map(str, ids)),
        }
    return {
        "用途": "离线核对导入报告，未核验供应商调用和账本，不作为真实验收或发布凭证",
        "状态": "已按同窗对照" if paired else "无可评分窗口",
        "总窗口": len(references.keys() | reports.keys()),
        "可评窗口": len(paired),
        "不可评窗口": len(excluded),
        "不可评原因": excluded,
        "运行关联": evidence,
        "基线": _summarize(paired, baseline) if paired else None,
        "候选": _summarize(paired, candidate) if paired else None,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, nargs="?")
    parser.add_argument("candidate", type=Path, nargs="?")
    parser.add_argument("--cases", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--reports", type=Path)
    mode.add_argument("--history", type=Path, help="本机只读快照，单独核对历史断点")
    args = parser.parse_args(argv)
    try:
        references = labels(args.cases or CASES)
        if args.history:
            if args.baseline or args.candidate or not args.cases:
                parser.error("--history 仅与 --cases 一起使用")
            _, recorded = review_set(args.history)
            report = {
                "用途": "历史分段与独立标注对照，未执行候选评测",
                "历史": score(references, recorded),
            }
        elif args.reports:
            if args.baseline or args.candidate or not args.cases:
                parser.error("--reports 仅与 --cases 一起使用")
            reports = parse_strict_json(args.reports.read_text(encoding="utf-8"))
            if not isinstance(reports, dict) or any(not key.strip() for key in reports):
                parser.error("报告应为非空样本 ID 到 PromptReviewResult 的映射")
            report = compare_reports(references, reports)
        else:
            if not args.baseline or not args.candidate:
                parser.error("须同时提供基线和候选文件")
            report = {"标注集": str(args.cases or CASES), "用途": "离线对照，未调用模型"}
            for name, path in (("基线", args.baseline), ("候选", args.candidate)):
                data = parse_strict_json(path.read_text(encoding="utf-8"))
                predictions = TypeAdapter(dict[str, BoundarySelection]).validate_python(data)
                report[name] = score(references, predictions)
    except (OSError, KeyError, TypeError, ValueError, StrictJSONError):
        # 第三方输入的校验异常可能含原文、供应商返回或重复键，不直接输出。
        parser.error("输入文件读取或校验失败，请核对 JSON 格式、重复 ID、样本范围与断点")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
