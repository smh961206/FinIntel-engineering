"""仅用合成原文和历史断点测试离线冻结、标注、再评分。"""

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from finintel.ai.resources import canonical_sha256
from finintel.ai.strict_json import strict_dumps
from finintel.transcription.reading_layout import (
    BoundarySelection,
    candidates,
    compile_selection,
    document_id,
    input_digest,
)
from finintel.transcription.reading_layout_jobs import Window, build_reading_envelope
from reading_blind import audit, blind_page, merge, review_set, save, summary
from reading_quality import compare_reports, labels, main
from test_reading_layout import line
from test_reading_quality import sample


def example(*, gaps: tuple[int, ...] = ()) -> dict[str, Any]:
    source = (
        line(5, "邻文。</script>\u2028"),
        line(6, "甲。乙。丙。"),
        line(7, "丁。"),
    )
    lines = tuple(
        s.model_copy(update={"end_ms": s.end_ms - 1000}) if s.sequence_no in gaps else s
        for s in source
    )
    spec = Window(
        content_id=uuid4(),
        part_no=1,
        window=1,
        digest=input_digest(lines),
        prompt_version_ids=(uuid4(), uuid4(), uuid4()),
        pilot_hash="snapshot",
        audio_gap_after=gaps,
    )
    options = candidates(lines, 1, gaps)
    envelope = build_reading_envelope(lines, options, spec)
    output = BoundarySelection(
        sentence_end_refs=["s6:2", "s6:4", "s6:6", "s7:2"],
        paragraph_end_refs=["s6:4", *(["s6:6"] if 6 in gaps else []), "s7:2"],
    )
    versions = [str(s.version_id) for s in lines]
    return {
        "entry": {
            "spec": spec.model_dump(mode="json"),
            "source_run_id": str(uuid4()),
            "session_id": str(uuid4()),
            "as_of": envelope.as_of.isoformat(),
            "envelope_hash": canonical_sha256(envelope.model_dump(mode="json")),
            "doc_id": str(document_id(spec.content_id, 1, 1)),
            "layout_digest": spec.digest,
            "sample_version_ids": versions,
            "prompts": [str(p) for p in spec.prompt_version_ids],
            "version_inputs": versions[::-1],
            "annotations": compile_selection(options, output),
        },
        "lines": [s.model_dump(mode="json") for s in lines],
    }


def test_blind_gap_rebuild_uses_frozen_neighbors_and_required_points() -> None:
    row = example(gaps=(5, 6))
    item, recorded = audit(row)
    _, options, envelope = item.rebuild()
    assert [s["sequence_no"] for s in envelope.payload["segments"]] == [6, 7]
    assert [c.boundary_ref for c in options if c.required] == ["s6:6", "s7:2"]
    assert item.label(recorded)["context"]["spec"]["audio_gap_after"] == [5, 6]
    # 只改邻文边界也会改变送模请求，分片版本号保持不变。
    row["entry"]["spec"]["audio_gap_after"] = [6]
    with pytest.raises(ValueError, match="重建历史入模请求"):
        audit(row)


@pytest.mark.parametrize("gaps", [[5], [7], [10], [6, 6]])
def test_blind_rejects_gap_without_matching_time_hole(gaps: list[int]) -> None:
    row = example()
    row["entry"]["spec"]["audio_gap_after"] = gaps
    with pytest.raises(ValueError, match="音频缺口"):
        audit(row)


def test_blind_history_and_frozen_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "history.jsonl"
    save(path, strict_dumps(example()) + "\n")
    items, recorded = review_set(path)
    (item,) = items
    assert not path.stat().st_mode & 0o077
    with pytest.raises(FileExistsError):
        save(path, "")
    html = blind_page(items)
    body = html.split('id="windows">')[1].split("</script>")[0]
    assert json.loads(body)[0]["segments"][0]["text"] == "邻文。</script>\u2028"
    for secret in ("annotations", "sentence_end_refs", str(item.source_run_id), item.envelope_hash):
        assert secret not in body
    assert "邻文。</script>" not in summary(items)
    human = {"sentence_end_refs": ["s6:4", "s6:6", "s7:2"], "paragraph_end_refs": ["s6:6", "s7:2"]}
    form = tmp_path / "download.json"
    form.write_text(strict_dumps({"format": "pt-026-blind.v1", "windows": {item.key: human}}))
    cases = tmp_path / "cases.jsonl"
    save(cases, merge(items, form))
    main(["--history", str(path), "--cases", str(cases)])
    report = json.loads(capsys.readouterr().out)
    assert report["历史"]["句末"]["误切"] == 1
    assert report["历史"]["段末"]["漏切"] == 1
    assert report["历史"]["段末"]["命中"] == 0
    refs = labels(cases)
    _, pair = sample(item.key)
    pair["sample_version_ids"] = item.versions
    pair["baseline"]["output"] = recorded[item.key].model_dump()
    pair["candidate"]["output"] = human
    result = compare_reports(refs, {item.key: pair})
    assert result["可评窗口"] == 1
    assert result["候选"]["段末"]["F1"] == 1
    refs[item.key]["context"]["segments"][0]["text"] = "变更邻文"
    assert compare_reports(refs, {item.key: pair})["可评窗口"] == 0


@pytest.mark.parametrize("fault", ["版本", "邻文", "时间", "运行", "伪造", "多余", "乱序", "缺口"])
def test_fail_closed(fault: str) -> None:
    row = example()
    entry = row["entry"]
    match fault:
        case "版本":
            entry["sample_version_ids"].reverse()
        case "邻文":
            row["lines"][0]["text"] = "另一个问题"
        case "时间":
            row["lines"][1]["start_ms"] += 1
        case "运行":
            entry["envelope_hash"] = "changed"
        case "伪造":
            entry["spec"]["pilot_hash"] = None
        case "多余":
            entry["annotations"][str(uuid4())] = {}
        case "乱序":
            row["lines"].reverse()
        case "缺口":
            entry["annotations"][row["lines"][-1]["id"]]["paragraph_ends"] = []
    with pytest.raises(ValueError, match=r"不匹配|摘要不符|未能精确重建|历史分片标注不同|缺少必须"):
        audit(row)


def test_duplicate_and_incomplete_blind_inputs(tmp_path: Path) -> None:
    record = example()
    item, output = audit(record)
    path = tmp_path / "batch.json"
    path.write_text((strict_dumps(record) + "\n") * 2)
    with pytest.raises(ValueError, match="重复"):
        review_set(path)
    path.write_text(strict_dumps({item.key: output.model_dump()}))
    with pytest.raises(ValueError, match="format"):
        merge([item], path)
    path.write_text(strict_dumps({"format": "pt-026-blind.v1", "windows": {}}))
    with pytest.raises(ValueError, match="漏标"):
        merge([item], path)
