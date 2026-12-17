"""POC-07 第三步。固定四个公开主题，一次性执行，禁止重试和自动重定向。"""

import asyncio
import json
import os
import re
import socket
import stat
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from budget import WEB_PRICE
from offline import Hop, check_chain

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "data/poc07/deepseek-20261217.jsonl"
CAP = Decimal("0.04")
TOPICS = (
    (
        "中国人民银行 2025 年第三季度货币政策执行报告",
        "pbc.gov.cn",
        ("2025", "第三季度", "货币政策"),
    ),
    ("国家统计局 2025 年 11 月 CPI", "stats.gov.cn", ("2025", "11月", "居民消费价格")),
    ("香港交易所 2025 年交易日历", "hkex.com.hk", ("2025", "交易")),
    ("Apple fiscal 2025 results", "apple.com", ("2025", "results", "Apple")),
)


def record(path: Path, event: str, **fields: object) -> None:
    row = {"at": datetime.now(UTC).isoformat(), "event": event, **fields}
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(row, ensure_ascii=False) + "\n")
        file.flush()
        os.fsync(file.fileno())
    print(event, flush=True)


def matches(body: str, terms: tuple[str, ...]) -> int:
    text = "".join(body.lower().split())
    return sum(term.lower() in text for term in terms)


def candidate(url: str, domain: str) -> bool:
    if (
        not url.isascii()
        or len(url) > 2048
        or not re.fullmatch(r"https://[a-z0-9.-]+/[a-zA-Z0-9_./-]*", url)
    ):
        return False
    parts = urlsplit(url)
    if parts.netloc not in {domain, "www." + domain} or ".." in parts.path:
        return False
    return (
        parts.path.lower().endswith((".html", ".htm", ".shtml", "/"))
        and parts.path != "/"
    )


async def public(url: str) -> bool:
    host = urlsplit(url).hostname
    if not host:
        return False
    try:
        async with asyncio.timeout(5):
            records = await asyncio.get_running_loop().getaddrinfo(
                host, 443, type=socket.SOCK_STREAM
            )
    except (OSError, TimeoutError):
        return False
    addresses = tuple(str(r[4][0]) for r in records)
    return check_chain((Hop(url, addresses),))


async def balance(client: httpx.AsyncClient) -> Decimal:
    response = await client.get("/user/balance")
    if response.status_code != 200:
        raise ValueError("balance")
    payload = response.json()
    rows = payload["balance_infos"]
    if len(rows) != 1 or rows[0]["currency"] != "CNY":
        raise ValueError("currency")
    amount = Decimal(rows[0]["total_balance"])
    if (
        not amount.is_finite()
        or amount < 0
        or (amount > 0 and payload["is_available"] is not True)
    ):
        raise ValueError("balance")
    return amount


class Probe:
    def __init__(self, client: httpx.AsyncClient, path: Path) -> None:
        self.client = client
        self.path = path
        self.calls: set[tuple[int, str]] = set()
        self.expected = Decimal(0)
        self.sources: dict[int, str] = {}

    async def request(self, i: int, kind: str) -> dict[str, Any]:
        if (
            i not in range(4)
            or kind not in ("search", "fetch")
            or (i, kind) in self.calls
        ):
            raise ValueError("scope")
        if (len(self.calls) + 1) * WEB_PRICE > CAP:
            raise ValueError("budget")
        query, domain, terms = TOPICS[i]
        payload: dict[str, object]
        if kind == "search":
            payload = {"query": query + " site:" + domain, "count": 10}
        else:
            url = self.sources[i]
            if not candidate(url, domain) or not await public(url):
                record(self.path, "skip_unsafe_or_unresolved", sample=i)
                return {}
            payload = {"url": url}
        await asyncio.sleep(2)
        self.calls.add((i, kind))
        record(self.path, "reserved", sample=i, kind=kind, cny=str(WEB_PRICE))
        start = time.monotonic()
        async with (
            asyncio.timeout(35),
            self.client.stream("POST", "/v1/tools/" + kind, json=payload) as response,
        ):
            code = response.status_code
            raw = bytearray()
            if code == 200:
                async for chunk in response.aiter_bytes():
                    if len(raw) + len(chunk) > 2_000_000:
                        raise ValueError("oversize")
                    raw.extend(chunk)
        ms = round((time.monotonic() - start) * 1000)
        extra: dict[str, object] = {}
        data: dict[str, Any] = {}
        if code == 200:
            data = json.loads(raw)
            if kind == "search":
                results = data["results"]
                if not isinstance(results, list) or len(results) > 10:
                    raise ValueError("shape")
                urls = [r["url"] for r in results]
                eligible = [r for r in results if candidate(r["url"], domain)]
                published = sum(bool(r.get("date")) for r in results)
                extra.update(
                    rows=len(results),
                    unique=len(set(urls)),
                    dated=published,
                    eligible=len(eligible),
                )
                if eligible:
                    best = max(
                        eligible,
                        key=lambda r: matches(
                            r["title"] + " " + (r.get("snippet") or ""), terms
                        ),
                    )
                    hits = matches(
                        best["title"] + " " + (best.get("snippet") or ""), terms
                    )
                    if hits >= 2:
                        self.sources[i] = best["url"]
                        extra.update(
                            rank=results.index(best) + 1,
                            source=best["url"],
                            matched=hits,
                            dated_source=bool(best.get("date")),
                            snippet_chars=len(best.get("snippet") or ""),
                        )
                billed = bool(results)
            else:
                body = data["content"]
                if not isinstance(body, str):
                    raise ValueError("shape")
                billed = bool(body.strip())
                extra.update(
                    chars=len(body),
                    matched=matches(body, terms),
                    title_present=bool(data.get("title")),
                )
        elif code in (400, 401, 402, 403, 404, 408, 413, 429, 500, 504):
            billed = False
        else:
            raise ValueError("unclassified")
        amount = WEB_PRICE if billed else Decimal(0)
        self.expected += amount
        record(
            self.path,
            "response",
            sample=i,
            kind=kind,
            http=code,
            elapsed_ms=ms,
            cny=str(amount),
            **extra,
        )
        if code != 200 and not (kind == "fetch" and code in (403, 404)):
            raise ValueError("stop")
        return data


async def execute(client: httpx.AsyncClient, path: Path) -> int:
    if await asyncio.to_thread(path.exists):
        print("existing_ledger")
        return 2
    before = await balance(client)
    if before < CAP:
        print("insufficient")
        return 2
    await asyncio.to_thread(path.parent.mkdir, mode=0o700, parents=True, exist_ok=True)
    await asyncio.to_thread(path.touch, mode=0o600, exist_ok=False)
    record(path, "preflight_cny_ok")
    probe = Probe(client, path)
    try:
        for i in range(4):
            await probe.request(i, "search")
            if i in probe.sources:
                await probe.request(i, "fetch")
            else:
                record(path, "skip_no_eligible_html", sample=i)
    except Exception as error:  # noqa: BLE001 - 账本只记录异常类型，避免泄露响应和凭据。
        record(path, "stopped_review_required", reason=type(error).__name__)
        return 3
    await asyncio.sleep(3)
    after = await balance(client)
    matched = before - after == probe.expected
    record(path, "balance_check", expected_cny=str(probe.expected), matched=matched)
    return 0 if matched else 4


def read_key() -> str:
    key = ROOT / "secrets/deepseek.key"
    if (
        key.is_symlink()
        or not key.is_file()
        or stat.S_IMODE(key.stat().st_mode) & 0o077
    ):
        raise ValueError("secret")
    return key.read_text().strip()


async def main() -> int:
    if sys.argv[1:] != ["--approved-20261217-search4-fetch4-cny0.04"]:
        return 2
    async with httpx.AsyncClient(
        base_url="https://api.deepseek.com",
        trust_env=False,
        headers={"Authorization": "Bearer " + await asyncio.to_thread(read_key)},
        timeout=30,
        follow_redirects=False,
    ) as client:
        return await execute(client, LEDGER)


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except Exception as exc:  # noqa: BLE001 - 顶层禁止打印含请求细节的异常。
        print("stop", type(exc).__name__)
        sys.exit(5)
