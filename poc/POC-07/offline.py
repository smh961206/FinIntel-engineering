"""POC-07 单轮、串行、仅合成响应。没有网络、凭据或真实结算入口。"""

import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from ipaddress import ip_address
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from budget import A_SHARE, LONGBRIDGE, MARKETS, SEARCH, WEB_PRICE, estimate
from finintel.ai.errors import AIError
from finintel.ai.strict_json import parse_strict_json
from finintel.ai.tools import ToolRegistry, ToolRunContext

type Route = tuple[str, str, str]  # 供应商、操作、按市场分开的长桥样本
type Status = Literal[
    "ok",
    "denied",
    "missing",
    "limited",
    "waiting_budget",
    "unknown",
    "blocked",
    "invalid",
]


@dataclass(frozen=True)
class Hop:
    url: str
    addresses: tuple[str, ...]


def check_chain(chain: tuple[Hop, ...]) -> bool:
    """检查合成的逐跳解析记录，不进行 DNS 查询或连接。"""
    if not chain or len(chain) > 4:
        return False
    pins: dict[str, frozenset[str]] = {}
    try:
        for hop in chain:
            if not hop.url.isascii() or any(
                ord(c) <= 32 or c in "\\\x7f" for c in hop.url
            ):
                return False
            url = urlsplit(hop.url)
            host = url.hostname
            if (
                url.scheme != "https"
                or not host
                or url.netloc.lower() not in (host, f"{host}:443")
                or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host)
                or ".." in host
                or host.endswith(".")
                or "." not in host
                or not hop.addresses
            ):
                return False
            answers = frozenset(hop.addresses)
            if pins.setdefault(host, answers) != answers:
                return False
            for raw in answers:
                address = ip_address(raw)
                if not address.is_global or address.is_multicast or "%" in raw:
                    return False
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class Fixture:
    # 仅由测试端提供，不接受模型指定的供应商、地址、费用或响应。
    route: Route
    price: Decimal | None
    outcome: Literal["ok", "denied", "limited", "timeout", "empty"] = "ok"
    content: str | None = None
    unit: str | None = None


@dataclass(frozen=True)
class Event:
    call_id: UUID
    status: Status
    amount: Decimal
    route: Route | None
    phase: Literal["attempt", "reconciled"] = "attempt"


@dataclass(frozen=True)
class Result:
    status: Status
    value: Decimal | None = None
    unit: str | None = None


class OfflineRun:
    def __init__(
        self,
        registry: ToolRegistry,
        source: str,
        approved: frozenset[Route],
        sources: dict[str, tuple[Hop, ...]],
        limit: Decimal = Decimal("0.04"),
    ) -> None:
        _, maximum = estimate(source)
        if not limit.is_finite() or not 0 <= limit <= maximum:
            raise ValueError("预算不在首轮范围内")
        self.registry = registry
        self.limit = limit
        self.sources = dict(sources)
        self.routes: dict[Route, tuple[str, int]] = {}
        for op, name in (("search", "search_web"), ("fetch", "fetch_webpage")):
            self.routes["deepseek", op, ""] = name, SEARCH[op]
        # 每类接口选取代表性样本；其余操作仍由真实验证步骤独立覆盖。
        for op, name in (
            ("snapshot" if source == "hithink" else "rt_k", "get_stock_quote"),
            ("income", "get_financial_report"),
            ("notice_list" if source == "hithink" else "anns_d", "get_company_filings"),
        ):
            self.routes[source, op, ""] = name, A_SHARE[source][op]
        for market in MARKETS:
            for op, name in (
                ("quote", "get_stock_quote"),
                ("annual", "get_financial_report"),
                ("filings", "get_company_filings"),
            ):
                self.routes["longbridge", op, market] = name, LONGBRIDGE[op]
        self.approved = approved
        self.attempts: Counter[Route] = Counter()
        self.audit: list[Event] = []
        self.pending: dict[UUID, Decimal] = {}
        self.sent: dict[UUID, Route] = {}
        self.stopped: set[str] = set()
        self.spent = Decimal(0)

    def reconcile(self, call_id: UUID, confirmed: Decimal) -> None:
        reserved = self.pending.get(call_id)
        if (
            reserved is None
            or not confirmed.is_finite()
            or confirmed not in (0, reserved)
        ):
            raise ValueError("对账金额或请求不匹配")
        self.spent += confirmed
        del self.pending[call_id]
        self.audit.append(
            Event(call_id, "ok", confirmed, self.sent[call_id], "reconciled")
        )

    def run(self, ctx: ToolRunContext, name: str, raw: str, sample: Fixture) -> Result:
        key = ctx.tool_call_id
        route = sample.route

        def finish(result: Result, cost: Decimal = Decimal(0)) -> Result:
            self.audit.append(
                Event(key, result.status, cost, route if route in self.routes else None)
            )
            return result

        if self.pending or key in self.sent:
            return finish(Result("blocked"))
        registered = self.routes.get(route)
        if not registered or route not in self.approved or registered[0] != name:
            return finish(Result("denied"))
        if route[0] in self.stopped:
            return finish(Result("blocked"))
        if self.attempts[route] >= registered[1]:
            return finish(Result("limited"))
        price = WEB_PRICE if route[0] == "deepseek" else Decimal(0)
        if (
            sample.price is None
            or not sample.price.is_finite()
            or sample.price != price
        ):
            return finish(Result("blocked"))
        if price + self.spent > self.limit:
            return finish(Result("waiting_budget"))
        try:
            args = parse_strict_json(raw, max_chars=100_000)
            if not isinstance(args, dict):
                return finish(Result("invalid"))
            self.registry.authorize(
                name=name, arguments=args, context=ctx, budget_available=True
            )
        except (AIError, RecursionError):
            return finish(Result("denied"))
        if route[0] != "deepseek":
            entity = route[2] or ("300033.SZ" if route[0] == "hithink" else "000001.SZ")
            if args.get("entity_refs", [args.get("entity_ref")]) != [entity]:
                return finish(Result("denied"))
        if name == "fetch_webpage" and not check_chain(
            self.sources.get(args["source_ref"], ())
        ):
            return finish(Result("denied"))

        self.pending[key] = price
        self.sent[key] = route
        self.attempts[route] += 1
        if sample.outcome == "timeout":
            return finish(Result("unknown"), price)
        # 合成拒绝、限流和空结果均模拟供应商已明确未计费的回执。
        if sample.outcome != "ok":
            del self.pending[key]
            if sample.outcome == "empty":
                return finish(Result("missing"))
            self.stopped.add(route[0])
            return finish(Result(sample.outcome))
        self.spent += self.pending.pop(key)
        if not sample.content:
            return finish(Result("missing"), price)
        if len(sample.content) > 65536 or re.search(r"[\ud800-\udfff]", sample.content):
            return finish(Result("invalid"), price)
        if len(sample.content.encode("utf-8")) > 65536:
            return finish(Result("invalid"), price)
        if name in {"search_web", "fetch_webpage", "get_company_filings"}:
            # 不解析正文为指令，不以公告列表或摘要推导金融事实。
            return finish(Result("ok"), price)
        if sample.unit not in {"CNY", "USD", "HKD"}:
            return finish(Result("missing"), price)
        if not re.fullmatch(r"-?[0-9]{1,30}(?:\.[0-9]{1,18})?", sample.content):
            return finish(Result("invalid"), price)
        value = Decimal(sample.content)
        return finish(Result("ok", value, sample.unit), price)
