"""本地评测脚本的无模型、无数据库回归。"""

import json
from pathlib import Path

import pytest
from whisper_compare import onset, percentile95, sentence_matches
from whisper_routes import choose, replay, risk


def test_time() -> None:
    item = {
        "start": 1200,
        "end": 2800,
        "words": [{"word": "市价", "start": 0.2}, {"word": "市值", "start": 1.2}],
    }
    assert onset(item, "市值") == pytest.approx(2.4)
    assert onset(item, "市") is None
    assert onset(item, "净值") is None
    assert onset({**item, "end": 2300}, "市值") is None
    assert percentile95([]) is None
    assert percentile95(list(map(float, range(1, 21)))) == 19


def test_sentence() -> None:
    assert sentence_matches("酒店。投资。", [3, 6], "打赏,投资") == [
        "- 酒店。 → 无可靠匹配",
        "- 投资。 → 投资",
    ]
    with pytest.raises(ValueError):
        sentence_matches("投资", [3], "投资")


def test_modes() -> None:
    assert choose("cloud-only", None, allow_cloud=False) == "review"
    assert choose("cloud-only", None, allow_cloud=True) == "cloud"
    assert choose("local-only", "异常", allow_cloud=True) == "review"
    assert choose("local-first", "异常", allow_cloud=False) == "review"
    assert choose("local-first", "异常", allow_cloud=True) == "cloud"
    assert choose("local-first", None, allow_cloud=True) == "local"
    with pytest.raises(ValueError):
        choose("default", None, allow_cloud=True)


def test_replay(tmp_path: Path) -> None:
    item = {
        "seq": 0,
        "text": "我说" * 10,
        "sha": "a",
        "words": [{"start": 0, "probability": 0.99}],
    }
    (tmp_path / "1-000.json").write_text(json.dumps(item))
    assert replay(tmp_path, "local-only", allow_cloud=True)[0]["text"] is None
    assert replay(tmp_path, "local-first", allow_cloud=False)[0]["source"] == "review"
    (tmp_path / "cloud.jsonl").write_text(
        json.dumps({"seq": 0, "sha": "b", "text": "错场"})
    )
    with pytest.raises(ValueError):
        replay(tmp_path, "local-first", allow_cloud=True)
    (tmp_path / "cloud.jsonl").write_text(
        json.dumps({"seq": 0, "sha": "a", "text": "同场"})
    )
    assert replay(tmp_path, "local-first", allow_cloud=True)[0]["text"] == "同场"
    assert risk({**item, "text": "价值投资"}) is None
    assert risk({**item, "words": []})
