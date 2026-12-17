import asyncio
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import hithink_probe as probe
import httpx
import pytest


@pytest.mark.parametrize(
    ("mode", "count", "status"),
    [
        ("ok", 8, 0),
        ("denied", 1, 3),
        ("limited", 1, 3),
        ("redirect", 1, 3),
        ("timeout", 1, 3),
        ("invalid_seq", 7, 4),
    ],
)
def test_free_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, count: int, status: int
) -> None:
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    ledger = tmp_path / "audit"
    calls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.host == "fuyao.aicubes.cn"
        assert request.url.path not in calls
        calls.append(request.url.path)
        if mode == "timeout":
            raise httpx.ReadTimeout("synthetic-secret")
        if mode == "redirect":
            return httpx.Response(302, headers={"location": "https://example.org/"})
        if mode in ("denied", "limited"):
            return httpx.Response(
                200,
                json={
                    "code": 4001 if mode == "limited" else 2003,
                    "message": "synthetic-secret",
                },
            )
        if len(calls) == 8:
            assert request.url.params["seq"] == "123"
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "seq": "123",
                    "title": "synthetic-secret",
                    "item": [],
                    "items": [{"seq": "bad" if mode == "invalid_seq" else "123"}],
                },
            },
        )

    async def run() -> None:
        async with httpx.AsyncClient(
            base_url=probe.BASE, transport=httpx.MockTransport(respond)
        ) as client:
            assert await probe.execute(client, ledger) == status
            assert await probe.execute(client, ledger) == 2

    asyncio.run(run())
    assert len(calls) == count
    assert "synthetic-secret" not in ledger.read_text()
    assert (
        sum(
            json.loads(line)["event"] == "reserved"
            for line in ledger.read_text().splitlines()
        )
        == count
    )


def test_financial_cutoff() -> None:
    row = {"report_date_ms": int(probe.ms("2026-01-01")), "operating_income": 0}
    checks, _ = probe.describe("income", {"item": [row]}, "")
    assert checks["metric_numeric"] and not checks["disclosed_by_cutoff"]


def test_dec17_sanitized_receipts() -> None:
    path = probe.ROOT / "docs/development/poc/POC-07/hithink-20261217.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) == 16
    last = None
    for op, start, end in zip(probe.requests(), rows[::2], rows[1::2], strict=True):
        assert start["op"] == op == end["op"]
        assert start["event"] == "reserved" and end["event"] == "response"
        assert end["http"] == 200 and end["business"] == 0
        sent = datetime.fromisoformat(start["at"])
        received = datetime.fromisoformat(end["at"])
        assert sent <= received
        if last is not None:
            assert (sent - last).total_seconds() >= 2
        last = received
        checks = end["checks"]
        if op in probe.REPORTS:
            assert checks["period_match"] and checks["metric_numeric"] and checks["cny"]
            assert not checks["disclosed_by_cutoff"]
        elif op in {"daily", "index_daily"}:
            assert (
                checks["days_match"]
                and checks["ohlc"]
                and checks["volume"]
                and checks["turnover"]
            )
        elif op == "snapshot":
            assert (
                checks["symbol_match"] and checks["last_price"] and checks["timestamp"]
            )
        elif op == "notice_list":
            assert (
                checks["date_only"] and checks["detail_link"] and not checks["pdf_link"]
            )
            assert not checks["publish_time"]
        else:
            assert checks["id_match"] and checks["summary"]
            assert not checks["original_link"] and not checks["publish_time"]


@pytest.mark.parametrize(
    ("days", "accepted"), [(0, False), (1, True), (365, True), (366, False)]
)
def test_disclosure_date_boundaries(days: int, accepted: bool) -> None:
    end = int(probe.ms("2024-12-31"))
    row = {"report_date_ms": end + days * 86400000, "period_end_ms": end}
    checks, _ = probe.disclosure_checks("income", {"item": [row]}, "")
    assert checks["same_as_period_end"] == (days == 0)
    assert checks["days_from_period_end"] == days
    assert checks["disclosed_by_cutoff"] == accepted


def test_disclosure_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    path = tmp_path / "followup"
    calls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.host == "fuyao.aicubes.cn"
        calls.append(request.url.path)
        data: dict[str, object]
        if request.url.path.endswith("/list"):
            assert request.url.params["limit"] == "20"
            data = {
                "items": [
                    {
                        "seq": "123",
                        "time": "secret-cursor",
                        "date": "2025-01-30",
                        "pc_url": "https://example.org/secret-path.shtml",
                    }
                ]
            }
        elif request.url.path.endswith("/detail"):
            assert request.url.params["seq"] == "123"
            data = {
                "seq": "123",
                "summary": {"file_url": "https://example.org/secret.pdf?token=abc"},
            }
        else:
            data = {"item": [{"period_end_ms": int(probe.ms("2024-12-31"))}]}
        return httpx.Response(200, json={"code": 0, "data": data})

    async def run() -> None:
        async with httpx.AsyncClient(
            base_url=probe.BASE, transport=httpx.MockTransport(respond)
        ) as client:
            assert await probe.execute(client, path, followup=True) == 0
            assert await probe.execute(client, path, followup=True) == 2

    asyncio.run(run())
    assert calls == [
        probe.requests()[n][0]
        for n in ("income", "balance", "cashflow", "notice_list", "notice_detail")
    ]
    raw = path.read_text()
    assert "secret" not in raw
    rows = [json.loads(line)["checks"] for line in raw.splitlines()[1::2]]
    assert not rows[0]["date_field_present"]
    assert (
        rows[3]["html_rows"] == 1
        and rows[3]["cursor_rows"] == 1
        and not rows[3]["publish_time"]
    )
    assert (
        rows[4]["pdf_reference"] and "file_url" in rows[4]["nonempty_candidate_fields"]
    )


def test_disclosure_receipts() -> None:
    path = probe.ROOT / "docs/development/poc/POC-07/hithink-disclosure-20261217.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) == 10
    previous = None
    for op, start, end in zip(
        (*probe.REPORTS, "notice_list", "notice_detail"),
        rows[::2],
        rows[1::2],
        strict=True,
    ):
        assert start["event"] == "reserved" and end["event"] == "response"
        assert start["op"] == end["op"] == op
        assert end["http"] == 200 and end["business"] == 0
        sent = datetime.fromisoformat(start["at"])
        if previous:
            assert (sent - previous).total_seconds() >= 2
        previous = datetime.fromisoformat(end["at"])
        assert sent <= previous
        checks = end["checks"]
        if op in probe.REPORTS:
            assert checks["period_match"] and checks["date_field_present"]
            assert checks["date_type"] == "int" and checks["digits"] == 13
            assert checks["local_midnight"] and checks["after_cutoff"]
            assert not checks["disclosed_by_cutoff"]
            assert date(2024, 12, 31) + timedelta(
                days=checks["days_from_period_end"]
            ) == date(2026, 3, 10)
        elif op == "notice_list":
            assert (
                checks["rows"]
                == checks["date_only_rows"]
                == checks["html_rows"]
                == checks["cursor_rows"]
                == 20
            )
            assert not checks["pdf_reference"] and not checks["publish_time"]
        else:
            assert checks["id_match"] and checks["summary"]
            assert not checks["pdf_reference"] and not checks["publish_time"]
