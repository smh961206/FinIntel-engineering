"""POC-07 第六步，固定标的与只读接口，禁用重定向和重试。"""

import asyncio
import hashlib
import hmac
import json
import os
import re
import stat
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx
from budget import LONGBRIDGE, MARKETS

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "data/poc07/longbridge-20261217.jsonl"
REPORT_LEDGER = LEDGER.with_name("longbridge-reports-20261217.jsonl")
REPORT_OPS = ("annual", "interim_or_quarter")
BASE = "https://openapi.longbridge.com"
NAMES = ("app_key", "app_secret", "access_token")
type Credentials = tuple[str, str, str]


def read_credentials(folder: Path) -> Credentials:
    def read(path: Path) -> str:
        if (
            path.is_symlink()
            or not path.is_file()
            or stat.S_IMODE(path.stat().st_mode) & 0o077
        ):
            raise ValueError("文件权限")
        return path.read_text(encoding="utf-8-sig").strip()

    files = [folder / f"longbridge_{name}.key" for name in NAMES]
    if all(f.is_file() for f in files):
        values = [read(f) for f in files]
    else:
        lines = [
            line.strip()
            for line in read(folder / "longbridge.key").splitlines()
            if line.strip()
        ]
        named = {}
        for line in lines:
            m = re.fullmatch(
                r"(?i)(?:longbridge_|longport_)?(app[ _]?key|app[ _]?secret|access[ _]?token)\s*[:=：]\s*(.+)",
                line,
            )
            if m:
                named[re.sub("[ _]", "", m[1].lower())] = m[2].strip().strip("\"'")
        values = [named[n.replace("_", "")] for n in NAMES] if named else lines
    if len(values) != 3 or any(
        not v or not v.isascii() or not v.isprintable() or " " in v for v in values
    ):
        raise ValueError("凭据格式")
    return values[0], values[1], values[2]


def signed_request(
    symbol: str, op: str, credentials: Credentials, ts: int
) -> httpx.Request:
    if symbol not in MARKETS or op not in LONGBRIDGE:
        raise ValueError("超出范围")
    query = {"symbol": symbol}
    payload: dict[str, object] = {}
    if op == "quote":
        endpoint = "quotes"
        payload = {"symbol": [symbol]}
    elif op == "daily":
        endpoint = "history-candlesticks"
        payload = {
            "symbol": symbol,
            "period": 1000,
            "adjust_type": 0,
            "query_type": 2,
            "date_request": {"start_date": "20251201", "end_date": "20251205"},
        }
    elif op == "filings":
        endpoint = "filings"
    elif op in {"annual", "interim_or_quarter"}:
        endpoint = "financial-reports"
        report = "af" if op == "annual" else ("saf" if symbol == "700.HK" else "q3")
        query.update(kind="ALL", report=report)
    else:
        raise ValueError("未知操作")
    method = "POST" if payload else "GET"
    path = "/v1/quote/" + endpoint
    qs = "" if payload else urlencode(sorted(query.items()))
    body = json.dumps(payload, separators=(",", ":")).encode() if payload else b""
    key, secret, token = credentials
    names = "authorization;x-api-key;x-timestamp"
    canonical = f"{method}|{path}|{qs}|authorization:{token}\nx-api-key:{key}\nx-timestamp:{ts}\n|{names}|"
    if body:
        canonical += hashlib.sha1(body).hexdigest()
    sign_input = "HMAC-SHA256|" + hashlib.sha1(canonical.encode()).hexdigest()
    signature = hmac.new(
        secret.encode(), sign_input.encode(), hashlib.sha256
    ).hexdigest()
    headers = {
        "Authorization": token,
        "X-Api-Key": key,
        "X-Timestamp": str(ts),
        "X-Api-Signature": f"HMAC-SHA256 SignedHeaders={names}, Signature={signature}",
        "Content-Type": "application/json",
    }
    return httpx.Request(
        method, BASE + path + ("?" + qs if qs else ""), headers=headers, content=body
    )


def numeric(value: object) -> bool:
    return bool(re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", str(value)))


def day(stamp: object, zone: ZoneInfo) -> str:
    if not re.fullmatch("[0-9]{10}", str(stamp)):
        return ""
    return datetime.fromtimestamp(int(str(stamp)), zone).date().isoformat()


def records(node: object) -> list[dict[str, Any]]:
    if isinstance(node, list):
        return [item for item in node if isinstance(item, dict)]
    if isinstance(node, dict):
        return [node]
    return []


def inspect(symbol: str, op: str, data: dict[str, Any]) -> dict[str, object]:
    zone = ZoneInfo("Asia/Hong_Kong" if symbol == "700.HK" else "America/New_York")
    if op == "quote":
        quotes = data.get("secu_quote") or []
        row = quotes[0] if quotes else {}
        return {
            "rows": len(quotes),
            "symbol_match": row.get("symbol") == symbol,
            "price": numeric(row.get("last_done")),
            "timestamp": bool(day(row.get("timestamp"), zone)),
            "delay_marker": any(
                k in row for k in ("is_delayed", "delay", "delay_minutes")
            ),
        }
    if op == "daily":
        bars = data.get("candlesticks") or []
        days = {day(r.get("timestamp"), zone) for r in bars}
        return {
            "rows": len(bars),
            "symbol_match": data.get("symbol") == symbol,
            "dates_match": len(bars) == 5
            and days == {f"2025-12-0{i}" for i in range(1, 6)},
            "ohlcv": bool(bars)
            and all(
                numeric(r.get(k))
                for r in bars
                for k in ("open", "high", "low", "close", "volume")
            ),
        }
    if op == "filings":
        items = data.get("items") or []
        return {
            "rows": len(items),
            "titles": sum(bool(r.get("title")) for r in items),
            "dated": sum(bool(day(r.get("publish_at"), zone)) for r in items),
            "with_links": sum(
                any(str(u).startswith("https://") for u in (r.get("file_urls") or []))
                for r in items
            ),
            "ids": sum(bool(r.get("id")) for r in items),
        }
    groups = records(data.get("list"))
    result: dict[str, object] = {"containers": len(groups)}
    complete = True
    for kind in ("IS", "BS", "CF"):
        sections = [g for row in groups for g in records(row.get(kind))]
        indicators = [i for g in sections for i in records(g.get("indicators"))]
        accounts = [a for i in indicators for a in records(i.get("accounts"))]
        values = [v for a in accounts for v in records(a.get("values"))]
        complete &= any(v.get("period") and numeric(v.get("value")) for v in values)
        result[kind] = {
            "sections": len(sections),
            "groups": len(indicators),
            "accounts": len(accounts),
            "values": len(values),
            "unit_marker": any(i.get("unit") for i in indicators + accounts + values),
            "period_labels": sorted(
                {
                    str(v["period"])
                    for v in values
                    if re.fullmatch(
                        r"(?i)(?:20[0-9]{2})?[- ]?(?:FY|Q[1-4]|H[12]|[12]H|AF|SAF|[1-4]Q)(?:20[0-9]{2})?",
                        str(v.get("period")),
                    )
                }
            ),
            "currencies": sorted(
                {
                    i["currency"]
                    for i in indicators
                    if re.fullmatch("[A-Z]{3}", str(i.get("currency", "")))
                }
            ),
            "years_with_values": sorted(
                {
                    int(v["year"])
                    for v in values
                    if re.fullmatch(r"20[0-9]{2}", str(v.get("year")))
                    and numeric(v.get("value"))
                }
            ),
            "periods": len({v["period"] for v in values if v.get("period")}),
            "numeric": sum(numeric(v.get("value")) for v in values),
            "ends_by_2025": any(
                "2000" <= day(v.get("fp_end"), zone) < "2026"
                and numeric(v.get("value"))
                for v in values
            ),
            "published": any(
                v.get("publish_at") or v.get("published_at") for v in values
            ),
            "revision": any(v.get("revision") for v in values),
        }
    result["complete"] = complete
    return result


def log(path: Path, event: str, symbol: str, op: str, **details: object) -> None:
    with path.open("a", encoding="utf8") as f:
        f.write(
            json.dumps(
                {
                    "at": datetime.now(UTC).isoformat(),
                    "event": event,
                    "symbol": symbol,
                    "op": op,
                    **details,
                }
            )
            + "\n"
        )
        f.flush()
        os.fsync(f.fileno())
    print(symbol, op, event, flush=True)


async def execute(
    client: httpx.AsyncClient,
    credentials: Credentials,
    path: Path,
    *,
    reports_only: bool = False,
) -> int:
    if (
        await asyncio.to_thread(path.exists)
        or MARKETS != ("700.HK", "AAPL.US")
        or len(LONGBRIDGE) != 5
    ):
        return 2
    await asyncio.to_thread(path.parent.mkdir, mode=0o700, parents=True, exist_ok=True)
    await asyncio.to_thread(path.touch, mode=0o600, exist_ok=False)
    complete = True
    operations = REPORT_OPS if reports_only else tuple(LONGBRIDGE)
    for symbol in MARKETS:
        for op in operations:
            await asyncio.sleep(2.1)
            req = signed_request(symbol, op, credentials, int(time.time()))
            log(path, "reserved", symbol, op)
            try:
                async with asyncio.timeout(30):
                    response = await client.send(
                        req, stream=True, follow_redirects=False
                    )
                    try:
                        status = response.status_code
                        raw = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(raw) + len(chunk) > 8000000:
                                raise ValueError("响应过大")
                            raw.extend(chunk)
                        if status != 200:
                            try:
                                failure = json.loads(raw)
                            except (ValueError, UnicodeError):
                                failure = {}
                            error_code = (
                                failure.get("code")
                                if isinstance(failure, dict)
                                else None
                            )
                            log(
                                path,
                                "stopped",
                                symbol,
                                op,
                                http=status,
                                business=error_code
                                if type(error_code) is int
                                else None,
                            )
                            return 3
                    finally:
                        await response.aclose()
                payload = json.loads(raw)
                code = payload.get("code")
                if type(code) is not int or code != 0:
                    log(
                        path,
                        "stopped",
                        symbol,
                        op,
                        http=status,
                        business=code if type(code) is int else None,
                    )
                    return 3
                data = payload.get("data") or {}
                checks = inspect(symbol, op, data)
                if op in REPORT_OPS:
                    checks["report"] = req.url.params["report"]
                    complete &= checks["complete"] is True
                log(
                    path, "response", symbol, op, http=status, business=0, checks=checks
                )
            except Exception as error:  # noqa: BLE001 - 日志只保留异常类型
                log(path, "unknown", symbol, op, reason=type(error).__name__)
                return 3
    return 0 if complete else 4


async def main() -> int:
    reports_only = sys.argv[1:] == ["--approved-20261217-reports-four"]
    if not reports_only and sys.argv[1:] != ["--approved-20261217-free-ten"]:
        return 2
    credentials = await asyncio.to_thread(read_credentials, ROOT / "secrets")
    async with httpx.AsyncClient(trust_env=False, timeout=25) as client:
        return await execute(
            client,
            credentials,
            REPORT_LEDGER if reports_only else LEDGER,
            reports_only=reports_only,
        )


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except Exception as exc:  # noqa: BLE001 - 不回显原始错误
        print(type(exc).__name__)
        sys.exit(5)
