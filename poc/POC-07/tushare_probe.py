"""POC-07 仅七项已授权的积分接口，串行 HTTPS，无重试或自动切换。"""

import asyncio
import json
import os
import stat
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "data/poc07/tushare-20261217.jsonl"
URL = "https://api.tushare.pro/"
STOCK = "000001.SZ"
INDEX = "000300.SH"
DAYS = {f"2025120{n}" for n in range(1, 6)}
REPORTS = {
    "income": "total_revenue",
    "balancesheet": "total_assets",
    "cashflow": "n_cashflow_act",
}
AUTHORIZED = (
    "daily",
    "adj_factor",
    "index_daily",
    "income",
    "balancesheet",
    "cashflow",
    "margin",
)


def plan(op: str) -> tuple[dict[str, str], list[str]]:
    if op not in AUTHORIZED:
        raise ValueError("未授权")
    if op == "margin":
        return {"trade_date": "20251205", "exchange_id": "SSE"}, [
            "trade_date",
            "exchange_id",
            "rzye",
            "rzmre",
            "rzrqye",
        ]
    if op in REPORTS:
        return {"ts_code": STOCK, "period": "20241231", "report_type": "1"}, [
            "ts_code",
            "end_date",
            "ann_date",
            "f_ann_date",
            "report_type",
            REPORTS[op],
        ]
    symbol = INDEX if op == "index_daily" else STOCK
    metrics = (
        ["adj_factor"]
        if op == "adj_factor"
        else ["open", "high", "low", "close", "vol", "amount"]
    )
    return {"ts_code": symbol, "start_date": min(DAYS), "end_date": max(DAYS)}, [
        "ts_code",
        "trade_date",
        *metrics,
    ]


def valid_number(v: object) -> bool:
    return type(v) is int or isinstance(v, Decimal) and v.is_finite()


def date_ok(value: object) -> bool:
    if (
        not isinstance(value, str)
        or len(value) != 8
        or not value.isascii()
        or not value.isdecimal()
    ):
        return False
    try:
        datetime.strptime(value, "%Y%m%d")
    except ValueError:
        return False
    return True


def inspect(op: str, data: dict[str, Any]) -> dict[str, object]:
    params, expected = plan(op)
    fields, items = data["fields"], data["items"]
    if (
        not isinstance(fields, list)
        or not isinstance(items, list)
        or len(fields) != len(set(fields))
    ):
        raise ValueError("结构异常")
    if any(not isinstance(row, list) or len(row) != len(fields) for row in items):
        raise ValueError("列数异常")
    rows = [dict(zip(fields, row, strict=True)) for row in items]
    missing = [key for key in expected if key not in fields]
    info: dict[str, object] = {"rows": len(rows), "missing_fields": missing}
    if not rows or missing:
        return info
    if op == "margin":
        info.update(
            scope_match=len(rows) == 1
            and all(rows[0][k] == v for k, v in params.items()),
            balances=all(valid_number(rows[0][k]) for k in expected[2:]),
        )
        return info
    info["symbol_match"] = all(row["ts_code"] == params["ts_code"] for row in rows)
    if op in REPORTS:
        metric = REPORTS[op]
        actual = [row["f_ann_date"] for row in rows]
        info.update(
            metric=metric,
            metric_numeric=all(valid_number(row[metric]) for row in rows),
            period_match=all(row["end_date"] == "20241231" for row in rows),
            consolidated=all(str(row["report_type"]) == "1" for row in rows),
            ann_valid=all(date_ok(row["ann_date"]) for row in rows),
            actual_valid=all(date_ok(day) for day in actual),
            actual_in_window=all(
                date_ok(day) and "20241231" < day <= "20251231" for day in actual
            ),
            dates_agree=all(
                row["ann_date"] == row["f_ann_date"] and date_ok(row["ann_date"])
                for row in rows
            ),
        )
        return info
    info["days_match"] = (
        len(rows) == len(DAYS) and {row["trade_date"] for row in rows} == DAYS
    )
    info["numeric"] = all(valid_number(row[k]) for k in expected[2:] for row in rows)
    if info["numeric"]:
        if op == "adj_factor":
            info["positive"] = all(row["adj_factor"] > 0 for row in rows)
        else:
            info["price_bounds"] = all(
                row["low"]
                <= min(row["open"], row["close"])
                <= max(row["open"], row["close"])
                <= row["high"]
                for row in rows
            )
    return info


def log(path: Path, event: str, op: str, **details: object) -> None:
    with path.open("a", encoding="utf8") as f:
        f.write(
            json.dumps(
                {
                    "at": datetime.now(UTC).isoformat(),
                    "event": event,
                    "op": op,
                    **details,
                }
            )
            + "\n"
        )
        f.flush()
        os.fsync(f.fileno())
    print(op, event, flush=True)


def read_token() -> str:
    path = ROOT / "secrets/tushare.key"
    if (
        path.is_symlink()
        or not path.is_file()
        or stat.S_IMODE(path.stat().st_mode) & 0o077
    ):
        raise ValueError("凭据权限")
    token = path.read_text().strip()
    if not token or not token.isascii() or any(c.isspace() for c in token):
        raise ValueError("凭据格式")
    return token


async def execute(client: httpx.AsyncClient, token: str, path: Path) -> int:
    if (
        await asyncio.to_thread(path.exists)
        or len(set(AUTHORIZED)) != 7
        or len(AUTHORIZED) != 7
    ):
        return 2
    await asyncio.to_thread(path.parent.mkdir, mode=0o700, parents=True, exist_ok=True)
    await asyncio.to_thread(path.touch, mode=0o600, exist_ok=False)
    for op in AUTHORIZED:
        params, fields = plan(op)
        await asyncio.sleep(2.1)
        log(path, "reserved", op)
        try:
            body = {
                "api_name": op,
                "token": token,
                "params": params,
                "fields": ",".join(fields),
            }
            async with (
                asyncio.timeout(30),
                client.stream(
                    "POST", URL, json=body, follow_redirects=False
                ) as response,
            ):
                if response.status_code != 200:
                    log(path, "stopped", op, http=response.status_code)
                    return 3
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(raw) + len(chunk) > 500000:
                        raise ValueError("响应过大")
                    raw.extend(chunk)
            result = json.loads(raw, parse_float=Decimal)
            code = result.get("code")
            if type(code) is not int or code != 0:
                log(
                    path,
                    "stopped",
                    op,
                    http=200,
                    business=code if type(code) is int else None,
                )
                return 3
            log(
                path,
                "response",
                op,
                http=200,
                business=0,
                checks=inspect(op, result["data"]),
            )
        except Exception as error:  # noqa: BLE001 - 不记录含凭据的请求或原始异常
            log(path, "unknown", op, reason=type(error).__name__)
            return 3
    return 0


async def main() -> int:
    if sys.argv[1:] != ["--approved-20261217-free-seven"]:
        return 2
    token = await asyncio.to_thread(read_token)
    async with httpx.AsyncClient(trust_env=False, timeout=25) as client:
        return await execute(client, token, LEDGER)


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except Exception as exc:  # noqa: BLE001 - 只输出异常类型
        print(type(exc).__name__)
        sys.exit(5)
