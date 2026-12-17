import asyncio
import json
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
import tushare_probe as probe


@pytest.mark.parametrize(
    ("mode", "result"),
    [("ok", 0), ("timeout", 3), ("redirect", 3), ("denied", 3), ("limit", 3)],
)
def test_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, result: int
) -> None:
    path = tmp_path / "test.jsonl"
    sent: list[str] = []
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    def respond(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "https://api.tushare.pro/" and req.method == "POST"
        payload = json.loads(req.content)
        assert payload["token"] == "synthetic-secret"
        sent.append(payload["api_name"])
        if mode == "timeout":
            raise httpx.ReadTimeout("synthetic-secret")
        if mode == "redirect":
            return httpx.Response(307, headers={"location": "https://example.org/"})
        if mode == "limit":
            return httpx.Response(429)
        if mode == "denied":
            return httpx.Response(200, json={"code": 2002, "msg": "synthetic-secret"})
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {"fields": payload["fields"].split(","), "items": []},
            },
        )

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            assert await probe.execute(client, "synthetic-secret", path) == result
            assert await probe.execute(client, "synthetic-secret", path) == 2

    asyncio.run(run())
    assert "synthetic-secret" not in path.read_text()
    assert sent == (
        [
            "daily",
            "adj_factor",
            "index_daily",
            "income",
            "balancesheet",
            "cashflow",
            "margin",
        ]
        if result == 0
        else ["daily"]
    )


@pytest.mark.parametrize(
    "op", ["rt_k", "anns_d", "etf_share_size", "us_income", "hk_income"]
)
def test_excluded(op: str) -> None:
    with pytest.raises(ValueError, match="未授权"):
        probe.plan(op)


@pytest.mark.parametrize(
    ("actual", "expected"),
    [("20250301", True), ("20250231", False), (None, False), ("20260101", False)],
)
def test_report(actual: str | None, expected: bool) -> None:
    _, fields = probe.plan("income")
    checks = probe.inspect(
        "income",
        {
            "fields": fields,
            "items": [["000001.SZ", "20241231", "20250301", actual, "1", 0]],
        },
    )
    assert checks["actual_in_window"] == expected
    assert checks["metric_numeric"]


def test_dec17_receipts() -> None:
    path = probe.ROOT / "docs/development/poc/POC-07/tushare-20261217.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) == 14
    previous = None
    for name, start, end in zip(probe.AUTHORIZED, rows[::2], rows[1::2], strict=True):
        assert start["op"] == end["op"] == name
        assert start["event"] == "reserved" and end["event"] == "response"
        assert end["http"] == 200 and end["business"] == 0
        sent = datetime.fromisoformat(start["at"])
        if previous:
            assert (sent - previous).total_seconds() >= 2
        previous = datetime.fromisoformat(end["at"])
        assert sent <= previous
        check = end["checks"]
        assert not check["missing_fields"]
        if name in probe.REPORTS:
            assert check["rows"] == (2 if name == "cashflow" else 1)
            assert all(
                check[k]
                for k in (
                    "symbol_match",
                    "metric_numeric",
                    "period_match",
                    "consolidated",
                    "actual_in_window",
                    "dates_agree",
                )
            )
        elif name == "margin":
            assert check["scope_match"] and check["balances"]
        else:
            assert check["days_match"] and check["numeric"] and check["symbol_match"]
            assert check["positive" if name == "adj_factor" else "price_bounds"]
