"""离线分词及分块的来源边界。"""

import asyncio
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.timeline.report_index import index_page, pieces, segment


def test_tokens() -> None:
    assert segment("原文样本，600000.SH，42.50") == "原 文 样 本 原文 文样 样本 600000.sh 42.50"


def test_body_and_anchors() -> None:
    anchor = uuid4()
    heading = "首段"
    text = "正文"
    section: dict[str, object] = {"heading": heading, "text": text, "anchor_refs": [str(anchor)]}
    header = "部分报告" * 180
    body = f"{header}\n\n{heading}\n\n{text}"
    rows = pieces(body, [section], [anchor])
    assert "".join(row[0] for row in rows[:-1]) == header
    assert all(row[1] is None for row in rows[:-1])
    assert rows[-1][1] == anchor
    with pytest.raises(ValueError, match="引用"):
        pieces(body, [section], [uuid4()])
    with pytest.raises(ValueError, match="正文"):
        pieces(body + "。", [section], [anchor])


def test_index_scan_isolates_failure(caplog: pytest.LogCaptureFixture) -> None:
    runtime = MagicMock()
    first, second = uuid4(), uuid4()
    result = MagicMock()
    result.all.return_value = [(first, uuid4()), (second, uuid4())]
    runtime.database.session.return_value.__aenter__.return_value.execute = AsyncMock(
        return_value=result
    )
    runtime.create_task = AsyncMock(side_effect=[ValueError("敏感正文"), None])
    assert asyncio.run(index_page(runtime, limit=2)) == second
    assert runtime.create_task.await_count == 2
    assert runtime.create_task.await_args.args[0].scope_key == str(second)
    assert str(first) in caplog.text
    assert "敏感正文" not in caplog.text
