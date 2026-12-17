import json
from pathlib import Path

import pytest
from finintel_poc04.desk import Desk, Group, Item, Save
from finintel_poc04.listening import Clip
from finintel_poc04.models import AsrResult


def load(folder: Path) -> Desk:
    def sample(key: str, text: str) -> Item:
        c = Clip(
            key,
            key,
            AsrResult(
                request_id=key, text=text, duration_ms=30000, elapsed_ms=10, source_sha256="a" * 64
            ),
        )
        return Item(key, folder / key, "", text, c)

    return Desk(
        {
            "assist": [sample("C", "机器初稿")],
            "blind": [sample("B", "沪指")],
            "chart": [Item("B3", folder / "img", "字段", "机器读数", readings=("42.00", "43.00"))],
        },
        folder,
    )


def save(d: Desk, g: Group, values: list[str]) -> None:
    d.save(
        Save(
            group=g,
            phase=d.phase(g),
            key=d.items(g)[0].key,
            rev=d.rev,
            values=values,
            status="done",
        )
    )


def test_blind_rounds_hide_each_other_and_disputes_block_score(tmp_path: Path) -> None:
    d = load(tmp_path)
    assert d.detail("assist", "C")["values"] == ["机器初稿", ""]
    save(d, "assist", ["机器初稿", "无"])
    save(d, "assist", ["机器初稿", "无"])
    assert d.score()["cer"] is None
    assert d.detail("blind", "B")["hint"] == ""
    save(d, "blind", ["沪市", "沪市"])
    d = load(tmp_path)
    assert d.detail("blind", "B")["values"] == ["", ""]
    assert not d.detail("blind", "B")["previous"]
    assert "沪市" not in d.export()
    save(d, "blind", ["沪指", "沪指"])
    assert d.score()["cer"] is None
    assert d.detail("blind", "B")["hint"] == "沪指"
    save(d, "blind", ["沪指", "沪指"])
    assert d.score()["cer"] == 0
    assert d.score()["clips"] == 1
    assert "沪指" in d.export()


def test_chart_two_rounds_preserve_precision(tmp_path: Path) -> None:
    d = load(tmp_path)
    assert not d.detail("chart", "B3")["hint"]
    save(d, "chart", ["42.00", "元"])
    assert not d.detail("chart", "B3")["hint"]
    save(d, "chart", ["42", "元"])
    assert d.chart_metrics()["fields"] == 0
    save(d, "chart", ["42.00", "元"])
    assert d.chart_metrics() == {"fields": 1, "OCR": 1, "Vision": 0}


def test_stale_draft_wrong_round_and_invalid_confirm(tmp_path: Path) -> None:
    d = load(tmp_path)
    draft = Save(group="blind", key="B", rev=0, phase=0, values=["保留", ""], status="draft")
    d.save(draft)
    with pytest.raises(ValueError, match="刷新"):
        d.save(draft)
    with pytest.raises(ValueError, match="刷新"):
        d.save(draft.model_copy(update={"rev": 1, "phase": 1}))
    with pytest.raises(ValueError, match="实体"):
        save(d, "blind", ["市场", "沪指"])
    assert load(tmp_path).detail("blind", "B")["values"] == ["保留", ""]
    assert d.phase("blind") == 0
    assert not (tmp_path / "B").exists()
    d.path.write_text(json.dumps({"dataset": "changed"}))
    with pytest.raises(ValueError, match="样本"):
        load(tmp_path)
