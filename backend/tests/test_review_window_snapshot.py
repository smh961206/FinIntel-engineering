"""冻结窗口不依赖下播后才出现的录制空洞。只接受有完整账本的原始首轮。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.ai.models import PromptEnvelope
from finintel.ai.resources import canonical_sha256
from finintel.timeline.window_review import check_window_sources, decode_window, settled_window
from test_analysis_review import sample


def snapshot(env: PromptEnvelope) -> dict[str, object]:
    messages = [
        {"role": "system", "content": "任务"},
        {"role": "system", "content": "协议"},
        {"role": "user", "content": "不可信数据\n" + env.model_dump_json()},
    ]
    return {"messages": messages, "messages_hash": canonical_sha256(messages)}


@pytest.mark.parametrize("change", ["message", "envelope", "corrupt", "role", "repair", "code"])
def test_require_first_request_and_both_digests(change: str) -> None:
    env = sample("PT-004" if change == "code" else "PT-003")
    data = snapshot(env)
    expected = canonical_sha256(env.model_dump(mode="json"))
    messages = data["messages"]
    assert isinstance(messages, list)
    if change == "message":
        messages[-1]["content"] += " "
    elif change == "envelope":
        expected = "0" * 64
    else:
        if change == "corrupt":
            messages[-1]["content"] += "}"
        if change == "role":
            messages[-1]["role"] = "assistant"
        if change == "repair":
            messages.append(messages[1])
        data["messages_hash"] = canonical_sha256(messages)
    with pytest.raises(ValueError, match="快照"):
        decode_window(data, expected)


def test_drift_of_window_and_coverage_are_distinct() -> None:
    env = sample("PT-003")
    frozen = decode_window(snapshot(env), canonical_sha256(env.model_dump(mode="json")))
    check_window_sources(frozen, env.model_copy(update={"payload": {"watermark": 900}}))
    for k in ("base_version_ref", "new_segments", "current_entries"):
        with pytest.raises(ValueError, match="基线"):
            check_window_sources(frozen, env.model_copy(update={"payload": {k: "不同"}}))
    with pytest.raises(ValueError, match="原文"):
        check_window_sources(frozen, env.model_copy(update={"anchors": env.anchors[::-1]}))


@pytest.mark.parametrize("change", ["ok", "legacy", "unknown", "ledger", "absent", "dup"])
def test_first_paid_call_only(change: str) -> None:
    run = uuid4()
    env = sample("PT-003")
    first = SimpleNamespace(
        request_key=f"{run}:chat:1",
        prompt_snapshot=None if change == "legacy" else snapshot(env),
        state="settled",
        id=uuid4(),
    )
    repair = SimpleNamespace(
        request_key=f"{run}:chat:2",
        prompt_snapshot={"ignored": True},
        state="unknown" if change == "unknown" else "settled",
        id=None if change == "ledger" else uuid4(),
    )
    rows = [repair, first]
    if change == "absent":
        rows.pop()
    if change == "dup":
        rows.append(first)
    result = MagicMock()
    result.all.return_value = rows
    db = MagicMock()
    db.execute = AsyncMock(return_value=result)
    read = settled_window(db, run, canonical_sha256(env.model_dump(mode="json")))
    if change in ("ok", "legacy"):
        assert asyncio.run(read) == (env if change == "ok" else None)
    else:
        with pytest.raises(ValueError, match="时间轴"):
            asyncio.run(read)
