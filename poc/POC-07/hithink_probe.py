"""POC-07 同花顺公开接口。只读、固定样本、一次性，输出仅含结构和校验结果。"""

import asyncio
import json
import os
import re
import stat
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from budget import A_SHARE

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "data/poc07/hithink-20261217.jsonl"
FOLLOWUP = ROOT / "data/poc07/hithink-disclosure-20261217.jsonl"
BASE = "https://fuyao.aicubes.cn"
ZONE = ZoneInfo("Asia/Shanghai")
STOCK = "300033.SZ"
INDEX = "000300.SH"
REPORTS = {
    "income": ("income-statements", "operating_income"),
    "balance": ("balance-sheets", "assets_total"),
    "cashflow": ("cash-flow-statements", "act_cash_flow_net"),
}


def ms(day: str) -> str:
    return str(int(datetime.fromisoformat(day).replace(tzinfo=ZONE).timestamp()) * 1000)


def requests() -> dict[str, tuple[str, dict[str, str]]]:
    window = {"interval": "1d", "start": ms("2025-12-01"), "end": ms("2025-12-05")}
    return {
        "snapshot": ("/api/a-share/prices/snapshot", {"thscodes": STOCK}),
        "daily": (
            "/api/a-share/prices/historical",
            dict(window, thscode=STOCK, adjust="forward"),
        ),
        "index_daily": (
            "/api/a-share-index/prices/historical",
            dict(window, thscode=INDEX),
        ),
        **{
            name: (
                "/api/a-share/financials/" + path,
                {
                    "thscode": STOCK,
                    "period": "annual",
                    "start": ms("2024-01-01"),
                    "end": ms("2024-12-31"),
                },
            )
            for name, (path, _) in REPORTS.items()
        },
        "notice_list": (
            "/api/news/notice/list",
            {"thscode": STOCK, "ctime": "0", "limit": "1", "classify": "all"},
        ),
        "notice_detail": ("/api/news/notice/detail", {}),
    }


def key_value() -> str:
    path = ROOT / "secrets/hithink.key"
    if (
        path.is_symlink()
        or not path.is_file()
        or stat.S_IMODE(path.stat().st_mode) & 0o077
    ):
        raise ValueError("secret")
    key = path.read_text().strip()
    if not key or not key.isascii() or any(c.isspace() for c in key):
        raise ValueError("secret")
    return key


def record(path: Path, event: str, **fields: object) -> None:
    with path.open("a", encoding="utf8") as file:
        line = {"at": datetime.now(UTC).isoformat(), "event": event, **fields}
        file.write(json.dumps(line) + "\n")
        file.flush()
        os.fsync(file.fileno())
    print(event, fields.get("op", ""), flush=True)


def number(v: object) -> bool:
    return type(v) is int or (isinstance(v, Decimal) and v.is_finite())


def describe(op: str, data: dict[str, Any], seq: str) -> tuple[dict[str, object], str]:
    if op == "notice_detail":
        return {
            "id_match": data.get("seq") == seq,
            "title": bool(data.get("title")),
            "summary": bool(data.get("summary")),
            "original_link": any(
                data.get(k) for k in ("pdf_url", "file_url", "original_url")
            ),
            "publish_time": any(
                data.get(k) for k in ("publish_time", "publish_at", "rec_time")
            ),
        }, seq
    rows = data.get("items" if op == "notice_list" else "item")
    if (
        not isinstance(rows, list)
        or not rows
        or not all(isinstance(r, dict) for r in rows)
    ):
        return {"missing": True}, seq
    row = rows[0]
    info: dict[str, object] = {"rows": len(rows)}
    if op == "notice_list":
        token = row.get("seq")
        seq = (
            token
            if isinstance(token, str) and re.fullmatch(r"[0-9]{1,32}", token)
            else ""
        )
        info.update(
            seq_valid=bool(seq),
            title=bool(row.get("title")),
            date_only=bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(row.get("date")))),
            detail_link=bool(row.get("pc_url")),
            pdf_link=str(row.get("pc_url")).lower().endswith(".pdf"),
            publish_time=any(
                row.get(k) for k in ("publish_time", "publish_at", "rec_time")
            ),
        )
    elif op == "snapshot":
        info.update(
            symbol_match=row.get("thscode") == STOCK,
            last_price=number(row.get("last_price")),
            volume=number(row.get("volume")),
            timestamp=number(data.get("timestamp")),
        )
    elif op in REPORTS:
        end = row.get("period_end_ms")
        published = row.get("report_date_ms")
        field = REPORTS[op][1]
        info.update(
            symbol_match=row.get("thscode") == STOCK,
            annual=row.get("period") == "annual",
            year_match=row.get("fiscal_year") == 2024,
            cny=row.get("currency") == "CNY",
            metric=field,
            metric_numeric=number(row.get(field)),
            period_match=str(end) == ms("2024-12-31"),
            disclosed_by_cutoff=type(published) is int
            and int(ms("2024-12-31")) < published < int(ms("2026-01-01")),
        )
    else:
        expected = {int(ms(f"2025-12-0{i}")) for i in range(1, 6)}
        info.update(
            days_match=len(rows) == 5 and {r.get("date_ms") for r in rows} == expected,
            ohlc=all(
                number(r.get(k))
                for r in rows
                for k in ("open_price", "high_price", "low_price", "close_price")
            ),
            volume=all(number(r.get("volume")) for r in rows),
            turnover=all(number(r.get("turnover")) for r in rows),
        )
    return info, seq


def disclosure_checks(
    op: str, data: dict[str, Any], seq: str
) -> tuple[dict[str, object], str]:
    info, seq = describe(op, data, seq)
    if info.get("missing"):
        return info, seq
    if op in REPORTS:
        row = data["item"][0]
        value = row.get("report_date_ms")
        info.update(
            date_field_present="report_date_ms" in row,
            date_type=type(value).__name__,
            same_as_period_end=value is not None and value == row.get("period_end_ms"),
            other_date_fields=sorted(
                k
                for k in row
                if re.fullmatch(
                    r"[a-z_]*(?:date|time|publish|announce|disclos|revision)[a-z_]*", k
                )
                and k != "report_date_ms"
            ),
        )
        if type(value) is int or (
            isinstance(value, str) and value.isdecimal() and len(value) <= 16
        ):
            stamp = int(value)
            info["digits"] = len(str(stamp))
            if 10**12 <= stamp < 10**13:
                day = datetime.fromtimestamp(stamp // 1000, ZONE)
                info.update(
                    local_midnight=day.hour
                    == day.minute
                    == day.second
                    == stamp % 1000
                    == 0,
                    days_from_period_end=(
                        day.date() - datetime.fromisoformat("2024-12-31").date()
                    ).days,
                    after_cutoff=stamp >= int(ms("2026-01-01")),
                )
        return info, seq
    items = data["items"] if op == "notice_list" else [data]
    info.update(
        top_fields=sorted(k for k in items[0] if re.fullmatch(r"[a-z_]{1,40}", k)),
        date_only_rows=sum(
            bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(row.get("date"))))
            for row in items
        ),
        cursor_rows=sum(bool(row.get("time")) for row in items),
        html_rows=sum(
            str(row.get("pc_url", ""))
            .split("?")[0]
            .lower()
            .endswith((".htm", ".shtml", ".html"))
            for row in items
        ),
    )
    # 仅检查响应结构及链接类型，不解析游标、不访问任何返回的地址。
    found: set[str] = set()
    pdf = False

    def inspect(obj: object) -> None:
        nonlocal pdf
        if isinstance(obj, dict):
            for key, val in obj.items():
                if val and re.fullmatch(
                    r"[a-z_]{0,25}(?:url|link|file|pdf|publish|date|time|attachment|content|body)[a-z_]{0,20}",
                    key,
                ):
                    found.add(key)
                inspect(val)
        elif isinstance(obj, list):
            for val in obj:
                inspect(val)
        elif isinstance(obj, str) and re.search(
            r"\.pdf(?:$|[?#\s\"'])", obj, re.IGNORECASE
        ):
            pdf = True

    inspect(items)
    info.update(nonempty_candidate_fields=sorted(found), pdf_reference=pdf)
    return info, seq


async def execute(
    client: httpx.AsyncClient, path: Path, *, followup: bool = False
) -> int:
    plan = requests()
    if (
        len(plan) != 8
        or dict.fromkeys(plan, 1) != A_SHARE["hithink"]
        or await asyncio.to_thread(path.exists)
    ):
        return 2
    if followup:
        plan = {
            k: plan[k]
            for k in ("income", "balance", "cashflow", "notice_list", "notice_detail")
        }
        plan["notice_list"][1]["limit"] = "20"
    await asyncio.to_thread(path.parent.mkdir, mode=0o700, parents=True, exist_ok=True)
    await asyncio.to_thread(path.touch, mode=0o600, exist_ok=False)
    seq = ""
    for op, (endpoint, params) in plan.items():
        if op == "notice_detail":
            if not seq:
                record(path, "skipped", op=op)
                return 4
            params["seq"] = seq
        await asyncio.sleep(2.1)
        record(path, "reserved", op=op)
        try:
            async with (
                asyncio.timeout(30),
                client.stream("GET", endpoint, params=params) as response,
            ):
                code = response.status_code
                if code != 200:
                    record(path, "stopped", op=op, http=code)
                    return 3
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(raw) + len(chunk) > 1_000_000:
                        raise ValueError("size")
                    raw.extend(chunk)
            result = json.loads(raw, parse_float=Decimal)
            business = result.get("code")
            if type(business) is not int or business != 0:
                record(
                    path,
                    "stopped",
                    op=op,
                    http=code,
                    business=business if type(business) is int else None,
                )
                return 3
            analyze = disclosure_checks if followup else describe
            info, seq = analyze(op, result["data"], seq)
            record(path, "response", op=op, http=code, business=0, checks=info)
        except Exception as error:  # noqa: BLE001 - 不回显响应、请求或凭据
            record(path, "unknown", op=op, reason=type(error).__name__)
            return 3
    return 0


async def main() -> int:
    followup = sys.argv[1:] == ["--approved-20261217-disclosure-five"]
    if not followup and sys.argv[1:] != ["--approved-20261217-free-eight"]:
        return 2
    key = await asyncio.to_thread(key_value)
    async with httpx.AsyncClient(
        base_url=BASE,
        headers={"X-api-key": key},
        trust_env=False,
        follow_redirects=False,
        timeout=25,
    ) as client:
        return await execute(
            client, FOLLOWUP if followup else LEDGER, followup=followup
        )


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except Exception as error:  # noqa: BLE001 - 只报告错误类型
        print(type(error).__name__)
        sys.exit(5)
