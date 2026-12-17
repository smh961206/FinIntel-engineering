import asyncio
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import deepseek_probe as probe
import httpx
import pytest


@pytest.mark.parametrize(
    ("fault", "code", "posts"),
    [
        ("none", 0, 8),
        ("timeout", 3, 1),
        ("limit", 3, 1),
        ("denied", 2, 0),
        ("empty", 0, 4),
        ("mismatch", 4, 8),
    ],
)
def test_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str, code: int, posts: int
) -> None:
    monkeypatch.setattr(probe, "public", AsyncMock(return_value=True))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    sent: list[str] = []
    ledger = tmp_path / "evidence"

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.deepseek.com"
        if request.method == "GET":
            assert request.url.path == "/user/balance"
            amount = "0" if fault == "denied" else "1"
            if sent and fault == "none":
                amount = "0.96"
            return httpx.Response(
                200,
                json={
                    "is_available": True,
                    "balance_infos": [{"currency": "CNY", "total_balance": amount}],
                },
            )
        sent.append(request.url.path)
        if fault == "timeout":
            raise httpx.ReadTimeout("synthetic-secret")
        if fault == "limit":
            return httpx.Response(429)
        if request.url.path == "/v1/tools/search":
            query, domain, _ = probe.TOPICS[(len(sent) - 1) // 2]
            return httpx.Response(
                200,
                json={
                    "results": []
                    if fault == "empty"
                    else [
                        {
                            "url": "https://www." + domain + "/fixture.html",
                            "title": query,
                            "snippet": "synthetic-secret",
                        }
                    ]
                },
            )
        assert request.url.path == "/v1/tools/fetch"
        return httpx.Response(200, json={"content": "synthetic-secret"})

    async def run() -> None:
        async with httpx.AsyncClient(
            base_url="https://api.deepseek.com", transport=httpx.MockTransport(respond)
        ) as client:
            assert await probe.execute(client, ledger) == code
            if ledger.exists():
                assert await probe.execute(client, ledger) == 2
                assert "synthetic-secret" not in ledger.read_text()
        assert len(sent) == posts

    asyncio.run(run())


@pytest.mark.parametrize(
    "url",
    [
        "http://www.apple.com/a.html",
        "https://apple.com.evil.org/x/",
        "https://user@apple.com/a/",
        "https://www.apple.com/a.pdf",
        "https://www.apple.com/a/?token=bad",
    ],
)
def test_url(url: str) -> None:
    assert not probe.candidate(url, "apple.com")


def test_dec17_live_evidence_without_network() -> None:
    path = probe.ROOT / "docs/development/poc/POC-07/deepseek-20261217.jsonl"
    records = [json.loads(line) for line in path.read_text().splitlines()]
    reserved = [r for r in records if r["event"] == "reserved"]
    responses = [r for r in records if r["event"] == "response"]
    assert len(reserved) == len(responses) == 5
    seen = set()
    previous = None
    for call, reply in zip(reserved, responses, strict=True):
        key = (call["sample"], call["kind"])
        assert key not in seen and key == (reply["sample"], reply["kind"])
        if key[1] == "fetch":
            assert (key[0], "search") in seen
        seen.add(key)
        sent = datetime.fromisoformat(call["at"])
        received = datetime.fromisoformat(reply["at"])
        assert sent <= received
        if previous is not None:
            assert (sent - previous).total_seconds() >= 2
        previous = received
        assert reply["http"] == 200 and call["cny"] == reply["cny"] == "0.005"
    assert seen == {(i, "search") for i in range(4)} | {(1, "fetch")}
    searches = [r for r in responses if r["kind"] == "search"]
    assert sum(r["rows"] for r in searches) == 40
    assert sum(r["dated"] for r in searches) == 29
    assert [r["eligible"] for r in searches] == [0, 1, 0, 0]
    assert probe.candidate(searches[1]["source"], probe.TOPICS[1][1])
    assert [r["chars"] for r in responses if r["kind"] == "fetch"] == [5502]
    assert records[-1]["event"] == "balance_check"
    assert records[-1]["matched"] is False
    assert (
        sum(Decimal(r["cny"]) for r in responses)
        == Decimal(records[-1]["expected_cny"])
        <= probe.CAP
    )
