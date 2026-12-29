import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import longbridge_probe as probe
import pytest
from pydantic import SecretStr

CREDS = ("dummy-key", "dummy-secret", "dummy-token")


@pytest.mark.parametrize(
    ("fault", "status"),
    [
        ("empty_reports", 4),
        ("timeout", 3),
        ("redirect", 3),
        ("permission", 3),
        ("limit", 3),
    ],
)
def test_longbridge_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str, status: int
) -> None:
    ledger = tmp_path / "ledger"
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    seen: set[tuple[str, bytes]] = set()

    def respond(req: httpx.Request) -> httpx.Response:
        assert req.url.host == "openapi.longbridge.com" and req.url.scheme == "https"
        assert (req.method, req.url.path) in {
            ("POST", "/v1/quote/quotes"),
            ("POST", "/v1/quote/history-candlesticks"),
            ("GET", "/v1/quote/financial-reports"),
            ("GET", "/v1/quote/filings"),
        }
        assert (
            req.headers["Authorization"] == CREDS[2]
            and req.headers["X-Api-Key"] == CREDS[0]
        )
        assert req.headers["X-Api-Signature"].startswith("HMAC-SHA256 SignedHeaders=")
        assert CREDS[1] not in str(req.headers)
        key = (str(req.url), req.content)
        assert key not in seen
        seen.add(key)
        if fault == "timeout":
            raise httpx.ReadTimeout("dummy-token")
        if fault == "redirect":
            return httpx.Response(307, headers={"location": "https://example.org/"})
        if fault == "limit":
            return httpx.Response(429)
        if fault == "permission":
            return httpx.Response(200, json={"code": 403, "message": "dummy-token"})
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {"items": [{"file_urls": ["https://example.org/dummy-token"]}]},
            },
        )

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            assert await probe.execute(client, CREDS, ledger) == status
            assert await probe.execute(client, CREDS, ledger) == 2

    asyncio.run(run())
    assert len(seen) == (10 if status == 4 else 1)
    assert "dummy" not in ledger.read_text()


def test_report_period_is_not_publish_time() -> None:
    values = [{"period": "FY2024", "value": "123.4", "fp_end": "1735603200"}]
    group = {"indicators": [{"accounts": [{"values": values}], "currency": "CNY"}]}
    info = probe.inspect("700.HK", "annual", {"list": {"IS": group}})
    assert isinstance(info["IS"], dict)
    assert info["IS"]["ends_by_2025"] and not info["IS"]["published"]
    assert info["IS"]["currencies"] == ["CNY"]


def test_reject_trade_or_unknown_symbol() -> None:
    for symbol, op in (("700.HK", "orders"), ("000001.SZ", "quote")):
        with pytest.raises(ValueError, match="超出范围"):
            probe.signed_request(symbol, op, CREDS, 1)


def test_credential_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    names = ("App Key", "App Secret", "Access Token")
    fields = dict(zip(names, map(SecretStr, CREDS), strict=True))
    read = AsyncMock(return_value=fields)
    monkeypatch.setattr(probe, "managed_credentials", read)
    assert asyncio.run(probe.read_credentials()) == CREDS
    read.return_value = dict(reversed(fields.items()))
    assert asyncio.run(probe.read_credentials()) == CREDS
    read.assert_called_with("longbridge")
    read.side_effect = ValueError("缺少已发布凭据")
    with pytest.raises(ValueError, match="缺少已发布凭据"):
        asyncio.run(probe.read_credentials())


def test_date_request() -> None:
    req = probe.signed_request("700.HK", "daily", CREDS, 1)
    assert json.loads(req.content)["date_request"] == {
        "start_date": "20251201",
        "end_date": "20251205",
    }


@pytest.mark.parametrize(
    ("op", "expected"),
    [
        ("filings", "87c875c2090e7b13f496044faab6df3da66c26986a48b40f0ade19e523bb6f93"),
        ("quote", "2ed2493eafd7a8ece55d634b430826ff6f2e2a0a081979537e3cb2bc59ca297a"),
    ],
)
def test_signature_against_openssl_fixture(op: str, expected: str) -> None:
    req = probe.signed_request("700.HK", op, CREDS, 1)
    assert req.headers["X-Api-Signature"].endswith("Signature=" + expected)


def test_reports_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    seen = []

    def respond(req: httpx.Request) -> httpx.Response:
        assert req.method == "GET" and req.url.path == "/v1/quote/financial-reports"
        params = dict(req.url.params)
        assert set(params) == {"kind", "symbol", "report"} and params["kind"] == "ALL"
        seen.append((params["symbol"], params["report"]))
        group = {
            "indicators": [
                {"accounts": [{"values": [{"period": "FY2024", "value": "0"}]}]}
            ]
        }
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {"list": dict.fromkeys(("IS", "BS", "CF"), group)},
            },
        )

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            path = tmp_path / "reports"
            assert await probe.execute(client, CREDS, path, reports_only=True) == 0
            assert await probe.execute(client, CREDS, path, reports_only=True) == 2

    asyncio.run(run())
    assert seen == [
        ("700.HK", "af"),
        ("700.HK", "saf"),
        ("AAPL.US", "af"),
        ("AAPL.US", "q3"),
    ]


@pytest.mark.parametrize("supplement", [False, True])
def test_recorded_coverage(supplement: bool) -> None:
    ledger = probe.REPORT_LEDGER if supplement else probe.LEDGER
    path = probe.ROOT / "docs/development/poc/POC-07" / ledger.name
    events = [json.loads(line) for line in path.read_text().splitlines()]
    ops = (
        probe.REPORT_OPS
        if supplement
        else ("quote", "daily", "annual", "interim_or_quarter", "filings")
    )
    assert [(e["symbol"], e["op"], e["event"]) for e in events] == [
        (symbol, op, event)
        for symbol in ("700.HK", "AAPL.US")
        for op in ops
        for event in ("reserved", "response")
    ]
    for e in events[1::2]:
        assert (e["http"], e["business"]) == (200, 0)
        checks = e["checks"]
        if e["op"] == "quote":
            assert (
                checks["rows"] == 1
                and checks["symbol_match"]
                and checks["price"]
                and checks["timestamp"]
            )
        elif e["op"] == "daily":
            assert (
                checks["rows"] == 5
                and checks["dates_match"]
                and checks["symbol_match"]
                and checks["ohlcv"]
            )
        elif e["op"] == "filings":
            assert all(
                checks[k] == 50
                for k in ("rows", "titles", "ids", "dated", "with_links")
            )
        else:
            for kind in ("IS", "BS", "CF"):
                group = checks[kind]
                assert (group["numeric"] > 0) == supplement
                if supplement:
                    assert group["periods"] >= 10 and group["ends_by_2025"]
                    assert not group["published"] and not group["revision"]
                    assert group["currencies"] == (
                        ["HKD"] if e["symbol"] == "700.HK" else ["USD"]
                    )
