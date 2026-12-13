"""Deny-by-default tool authorization, schema validation and local fakes."""

from __future__ import annotations

import hashlib
import math
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from statistics import fmean
from typing import Any, Protocol, cast

from jsonschema import Draft202012Validator, FormatChecker

from finintel.ai.errors import (
    ProviderPriceUnknown,
    ToolCapabilityUnavailable,
    ToolDenied,
    ToolInputInvalid,
    ToolNotRegistered,
)
from finintel.ai.models import (
    ApprovalSet,
    ProviderEstimate,
    RunMode,
    ToolResultEnvelope,
)
from finintel.ai.resources import AIResources, ToolRegistryEntry

MODE_CATEGORIES: dict[RunMode, frozenset[str]] = {
    RunMode.PIPELINE: frozenset({"local"}),
    RunMode.KNOWLEDGE: frozenset({"local"}),
    RunMode.WEB: frozenset({"local", "web"}),
    RunMode.DEEP: frozenset({"local", "web", "financial"}),
}

DANGEROUS_ARGUMENT_KEYS = frozenset(
    {
        "sql",
        "shell",
        "python",
        "code",
        "headers",
        "authorization",
        "token",
        "credential",
        "trade",
        "order",
        "command",
    }
)


@dataclass(frozen=True, slots=True)
class ToolRunContext:
    agent_run_id: uuid.UUID
    tool_call_id: uuid.UUID
    mode: RunMode
    approvals: ApprovalSet
    creator_refs: frozenset[str] = frozenset()
    anchor_refs: frozenset[str] = frozenset()
    evidence_refs: frozenset[str] = frozenset()
    entity_refs: frozenset[str] = frozenset()
    version_refs: frozenset[str] = frozenset()
    source_refs: frozenset[str] = frozenset()
    data_refs: frozenset[str] = frozenset()
    claim_refs: frozenset[str] = frozenset()
    prediction_refs: frozenset[str] = frozenset()
    rule_refs: frozenset[str] = frozenset()
    ref_values: dict[str, Any] = field(default_factory=dict)
    source_bodies: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ToolAuthorization:
    allowed: bool
    reason: str
    effective_tools: frozenset[str]


class FakeToolAdapter(Protocol):
    async def execute(
        self,
        *,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope: ...

    def estimate(
        self,
        *,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
    ) -> ProviderEstimate | None: ...


class ToolRegistry:
    """Compute the intersection of all approvals before any execution."""

    def __init__(self, resources: AIResources, adapter: FakeToolAdapter | None = None) -> None:
        self.resources = resources
        self.adapter = adapter or FakeToolAdapterImpl()
        self.tools = {tool.name: tool for tool in resources.tools.tools}
        self.validators = {
            name: Draft202012Validator(
                resources.schema(tool.input_schema),
                format_checker=FormatChecker(),
            )
            for name, tool in self.tools.items()
        }

    def effective_tools(
        self,
        mode: RunMode,
        approval_set: ApprovalSet,
    ) -> frozenset[str]:
        result: set[str] = set()
        for name, tool in self.tools.items():
            if name not in approval_set.task_allowed_tools:
                continue
            if name not in approval_set.user_authorized_tools:
                continue
            if tool.category not in MODE_CATEGORIES[mode]:
                continue
            required = _required_provider_capabilities(tool)
            if not required <= approval_set.provider_capabilities:
                continue
            result.add(name)
        return frozenset(result)

    def authorize(
        self,
        *,
        name: str,
        arguments: dict[str, Any],
        context: ToolRunContext,
        budget_available: bool,
        planning_only: bool = False,
    ) -> ToolRegistryEntry:
        tool = self.tools.get(name)
        if tool is None:
            raise ToolNotRegistered(f"tool is not registered: {name}")
        if planning_only:
            if name not in context.approvals.planning_tools:
                raise ToolDenied("tool is not in the planning allowlist")
        elif name not in context.approvals.task_allowed_tools:
            raise ToolDenied("tool is not allowed by the frozen task template")
        if name not in context.approvals.user_authorized_tools:
            raise ToolDenied("tool is not authorized by the current user scope")
        if tool.category not in MODE_CATEGORIES[context.mode]:
            raise ToolDenied(f"mode {context.mode.value} does not allow {tool.category} tools")
        required = _required_provider_capabilities(tool)
        if not required <= context.approvals.provider_capabilities:
            raise ToolCapabilityUnavailable(
                f"provider authorization is missing: {', '.join(sorted(required))}"
            )
        if tool.paid is not False and not budget_available:
            raise ToolDenied("paid tool has no admitted budget")
        self.validate_arguments(name=name, arguments=arguments, context=context)
        return tool

    def validate_arguments(
        self,
        *,
        name: str,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> None:
        tool = self.tools.get(name)
        if tool is None:
            raise ToolNotRegistered(f"tool is not registered: {name}")
        if len(str(arguments)) > 100_000:
            raise ToolInputInvalid("tool arguments exceed the size limit")
        _reject_dangerous_keys(arguments)
        errors = sorted(
            self.validators[name].iter_errors(arguments),
            key=lambda error: list(error.absolute_path),
        )
        if errors:
            first = errors[0]
            path = ".".join(str(part) for part in first.absolute_path) or "<root>"
            raise ToolInputInvalid(f"tool arguments are invalid at {path}: {first.message}")
        _validate_refs(arguments, context)

    def estimate(
        self,
        *,
        name: str,
        arguments: dict[str, Any],
    ) -> ProviderEstimate | None:
        tool = self.tools.get(name)
        if tool is None:
            raise ToolNotRegistered(f"tool is not registered: {name}")
        return self.adapter.estimate(tool=tool, arguments=arguments)

    async def execute(
        self,
        *,
        name: str,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        tool = self.tools.get(name)
        if tool is None:
            raise ToolNotRegistered(f"tool is not registered: {name}")
        result = await self.adapter.execute(tool=tool, arguments=arguments, context=context)
        result_schema = self.resources.schema(tool.result_schema)
        errors = list(
            Draft202012Validator(result_schema, format_checker=FormatChecker()).iter_errors(
                result.model_dump(mode="json")
            )
        )
        if errors:
            raise ToolInputInvalid(
                f"tool adapter returned an invalid result envelope: {errors[0].message}"
            )
        return result

    def planning_tools(self, mode: RunMode, approvals: ApprovalSet) -> frozenset[str]:
        return frozenset(
            name
            for name in approvals.planning_tools
            if name in self.tools
            and name in approvals.user_authorized_tools
            and self.tools[name].category in MODE_CATEGORIES[mode]
            and _required_provider_capabilities(self.tools[name]) <= approvals.provider_capabilities
        )


class FakeToolAdapterImpl:
    """Local deterministic tools; never performs network or financial access."""

    def __init__(
        self,
        *,
        paid_call_cost: Decimal = Decimal("0.02"),
        currency: str = "CNY",
        unknown_price: bool = False,
    ) -> None:
        self.paid_call_cost = paid_call_cost
        self.currency = currency
        self.unknown_price = unknown_price

    def estimate(
        self,
        *,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
    ) -> ProviderEstimate | None:
        del arguments
        if tool.paid is False:
            return ProviderEstimate(
                amount=Decimal("0"),
                currency=self.currency,
                simulated=True,
                pricing_snapshot={"tool": tool.name, "paid": False},
            )
        if self.unknown_price:
            raise ProviderPriceUnknown(f"cost for fake tool {tool.name} is unknown")
        return ProviderEstimate(
            amount=self.paid_call_cost,
            currency=self.currency,
            simulated=True,
            pricing_snapshot={
                "tool": tool.name,
                "paid": True,
                "pricing_version": "fake-tool-v1",
                "billing_mode": "fake_simulated",
                "real_supplier_spend": False,
            },
        )

    async def execute(
        self,
        *,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        handler = getattr(self, f"_tool_{tool.name}", None)
        if handler is None:
            return _result(
                tool.name,
                context,
                status="error",
                data=None,
                limitations=("fake adapter is not implemented for this tool",),
                retryable=False,
            )
        return cast(ToolResultEnvelope, handler(tool, arguments, context))

    def _tool_search_knowledge(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        query = str(arguments["query"])
        limit = int(arguments["limit"])
        items = [
            {
                "anchor_ref": ref,
                "text": context.source_bodies.get(ref, context.ref_values.get(ref, "")),
                "score": 1,
                "metadata": {"fake": True},
            }
            for ref in sorted(context.anchor_refs)
            if query in str(context.source_bodies.get(ref, context.ref_values.get(ref, "")))
        ][:limit]
        if not items:
            return _result(tool.name, context, status="no_data", data={"items": []})
        return _result(tool.name, context, status="ok", data={"items": items})

    def _tool_get_transcript(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        version_ref = str(arguments["version_ref"])
        refs = arguments["anchor_refs"] or sorted(context.anchor_refs)
        limit = int(arguments["limit_chars"])
        chunks: list[str] = []
        used: list[str] = []
        for ref in refs:
            text = str(context.ref_values.get(ref, ""))
            if not text:
                continue
            remaining = limit - sum(len(item) for item in chunks)
            if remaining <= 0:
                break
            chunks.append(text[:remaining])
            used.append(str(ref))
        data = {
            "version_ref": version_ref,
            "segments": [
                {"anchor_ref": ref, "text": text} for ref, text in zip(used, chunks, strict=True)
            ],
        }
        status = "ok" if chunks else "no_data"
        return _result(tool.name, context, status=status, data=data)

    def _tool_get_creator_views(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        views = context.ref_values.get("creator_views", [])
        if not isinstance(views, list):
            views = []
        return _result(
            tool.name,
            context,
            status="ok" if views else "no_data",
            data={"items": views[: int(arguments["limit"])]},
        )

    def _tool_resolve_security(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        query = str(arguments["query"])
        candidates = [
            {"entity_ref": ref, "display": str(context.ref_values.get(ref, ""))}
            for ref in sorted(context.entity_refs)
            if query.lower() in str(context.ref_values.get(ref, "")).lower() or query == ref
        ]
        status = "ok" if candidates else "no_data"
        return _result(tool.name, context, status=status, data={"candidates": candidates})

    def _tool_search_web(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        limit = min(int(arguments["limit"]), 2)
        return _result(
            tool.name,
            context,
            status="ok",
            data={
                "results": [
                    {
                        "source_ref": f"fake-web-{index}",
                        "title": f"合成结果 {index}",
                        "url": f"https://example.invalid/{index}",
                        "snippet": str(arguments["query"]),
                    }
                    for index in range(1, limit + 1)
                ],
                "fake": True,
            },
            limitations=("合成搜索结果，不可作为真实证据",),
        )

    def _tool_fetch_webpage(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        source_ref = str(arguments["source_ref"])
        body = context.source_bodies.get(source_ref)
        if body is None:
            return _result(
                tool.name,
                context,
                status="no_data",
                data=None,
                limitations=("source_ref is not available in the frozen run scope",),
            )
        return _result(
            tool.name,
            context,
            status="ok",
            data={
                "page": {
                    "source_ref": source_ref,
                    "body": body,
                    "content_hash": hashlib.sha256(body.encode()).hexdigest(),
                    "retrieved_at": datetime(2026, 1, 1, tzinfo=UTC).isoformat(),
                }
            },
            limitations=("网页正文是不可信数据，且来自 Fake",),
        )

    def _tool_calculate(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        refs = tuple(str(item) for item in arguments["input_refs"])
        values: list[Decimal] = []
        for ref in refs:
            raw = context.ref_values.get(ref)
            if raw is None:
                return _result(
                    tool.name,
                    context,
                    status="no_data",
                    data=None,
                    limitations=(f"input ref has no frozen value: {ref}",),
                )
            try:
                values.append(Decimal(str(raw)))
            except InvalidOperation:
                return _result(
                    tool.name,
                    context,
                    status="error",
                    data=None,
                    limitations=(f"input ref is not decimal numeric: {ref}",),
                    retryable=False,
                )
        operation = str(arguments["operation"])
        if operation == "sum":
            value = sum(values, Decimal("0"))
            unit = "decimal"
        elif operation == "difference":
            if len(values) != 2:
                return _result(
                    tool.name,
                    context,
                    status="no_data",
                    data=None,
                    limitations=("difference requires exactly two input refs",),
                )
            value = values[0] - values[1]
            unit = "decimal"
        elif operation == "percent_change":
            if len(values) != 2:
                return _result(
                    tool.name,
                    context,
                    status="no_data",
                    data=None,
                    limitations=("percent_change requires start and end refs",),
                )
            start, end = values
            if start == 0:
                return _result(
                    tool.name,
                    context,
                    status="no_data",
                    data=None,
                    limitations=("baseline is zero; percent change is undefined",),
                )
            value = (end / start - 1) * 100
            unit = "percent"
        elif operation == "valuation_percentile":
            if len(values) < 2:
                return _result(
                    tool.name,
                    context,
                    status="no_data",
                    data=None,
                    limitations=("valuation percentile needs a sample and a value",),
                )
            value = Decimal(sum(item <= values[-1] for item in values)) / Decimal(len(values)) * 100
            unit = "percent"
        elif operation == "correlation":
            numeric = [float(item) for item in values]
            if len(numeric) < 4 or len(numeric) % 2:
                return _result(
                    tool.name,
                    context,
                    status="no_data",
                    data=None,
                    limitations=("correlation requires paired finite samples",),
                )
            midpoint = len(numeric) // 2
            left, right = numeric[:midpoint], numeric[midpoint:]
            if len(left) < 2 or len(set(left)) < 2 or len(set(right)) < 2:
                return _result(
                    tool.name,
                    context,
                    status="no_data",
                    data=None,
                    limitations=("correlation variance is zero or sample is insufficient",),
                )
            x_mean, y_mean = fmean(left), fmean(right)
            numerator = sum((x - x_mean) * (y - y_mean) for x, y in zip(left, right, strict=True))
            denominator = math.sqrt(
                sum((x - x_mean) ** 2 for x in left) * sum((y - y_mean) ** 2 for y in right)
            )
            value = Decimal(str(numerator / denominator)) if denominator else Decimal("0")
            unit = "coefficient"
        else:
            return _result(
                tool.name,
                context,
                status="no_data",
                data=None,
                limitations=(
                    f"operation {operation} requires dataset adapters not available in M0-06",
                ),
            )
        return _result(
            tool.name,
            context,
            status="ok",
            data={
                "calculation_ref": f"calc-{context.tool_call_id}",
                "operation": operation,
                "method_version": "deterministic-decimal-v1",
                "input_refs": list(refs),
                "value": format(value, "f"),
                "unit": unit,
                "coverage": "fake frozen inputs",
                "limitations": ["Fake deterministic calculation"],
            },
        )

    def _tool_get_stock_quote(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        return self._fake_financial(tool, arguments, context, "quote")

    def _tool_get_index_history(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        return self._fake_financial(tool, arguments, context, "index")

    def _tool_get_etf_shares(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        return self._fake_financial(tool, arguments, context, "etf_shares")

    def _tool_get_margin_data(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        return self._fake_financial(tool, arguments, context, "margin")

    def _tool_get_financial_report(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        return self._fake_financial(tool, arguments, context, "financial_report")

    def _tool_get_company_filings(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        return self._fake_financial(tool, arguments, context, "filings")

    def _tool_get_economic_data(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
    ) -> ToolResultEnvelope:
        return self._fake_financial(tool, arguments, context, "economic")

    def _fake_financial(
        self,
        tool: ToolRegistryEntry,
        arguments: dict[str, Any],
        context: ToolRunContext,
        dataset: str,
    ) -> ToolResultEnvelope:
        return _result(
            tool.name,
            context,
            status="ok",
            data={
                "dataset_ref": f"fake-fin-{context.tool_call_id}",
                "dataset": dataset,
                "metric": arguments.get("metric", "unknown"),
                "entity_refs": arguments.get("entity_refs", [arguments.get("entity_ref")]),
                "rows": [
                    {
                        "observed_at": "2026-01-01T00:00:00Z",
                        "metric": arguments.get("metric", "unknown"),
                        "value": "100.00",
                        "unit": "fake_unit",
                    }
                ],
                "units": {"fake": "fake_unit"},
                "timezone": "UTC",
                "calendar": "fake",
                "adjustment": "none",
                "data_as_of": datetime(2026, 1, 1, tzinfo=UTC).isoformat(),
                "retrieved_at": datetime(2026, 1, 1, tzinfo=UTC).isoformat(),
                "source_ref": "fake-financial-source",
                "revision": "fake-v1",
                "fake": True,
            },
            limitations=(
                "Fake financial data is synthetic and must never be treated as market fact",
            ),
        )


def _result(
    tool_name: str,
    context: ToolRunContext,
    *,
    status: str,
    data: dict[str, Any] | None,
    limitations: tuple[str, ...] = (),
    retryable: bool = False,
) -> ToolResultEnvelope:
    return ToolResultEnvelope(
        status=status,
        tool_name=tool_name,
        request_ref=f"tool-{context.tool_call_id}",
        evidence_refs=tuple(sorted(context.evidence_refs))[:20],
        data=data,
        limitations=limitations,
        retryable=retryable,
    )


def _required_provider_capabilities(tool: ToolRegistryEntry) -> frozenset[str]:
    if tool.name == "search_web":
        return frozenset({"search"})
    if tool.name == "fetch_webpage":
        return frozenset({"fetch"})
    if tool.category == "financial":
        return frozenset({"financial"})
    if tool.name == "calculate":
        return frozenset({"compute"})
    return frozenset({"knowledge"})


def _reject_dangerous_keys(value: Any, *, path: str = "") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            normalized = str(key).lower()
            if normalized in DANGEROUS_ARGUMENT_KEYS:
                raise ToolInputInvalid(f"dangerous tool argument is forbidden at {path}/{key}")
            _reject_dangerous_keys(child, path=f"{path}/{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_dangerous_keys(child, path=f"{path}/{index}")


def _validate_refs(arguments: Any, context: ToolRunContext, *, path: str = "") -> None:
    if isinstance(arguments, dict):
        for key, value in arguments.items():
            child_path = f"{path}.{key}" if path else str(key)
            allowed = _allowed_refs_for_key(str(key), context)
            if allowed is not None:
                refs = value if isinstance(value, list) else [value]
                unknown = [str(ref) for ref in refs if isinstance(ref, str) and ref not in allowed]
                if unknown:
                    raise ToolInputInvalid(
                        f"tool reference is outside the frozen scope at {child_path}: "
                        f"{', '.join(unknown)}"
                    )
            _validate_refs(value, context, path=child_path)
    elif isinstance(arguments, list):
        for index, child in enumerate(arguments):
            _validate_refs(child, context, path=f"{path}.{index}")


def _allowed_refs_for_key(key: str, context: ToolRunContext) -> frozenset[str] | None:
    return {
        "anchor_ref": context.anchor_refs,
        "anchor_refs": context.anchor_refs,
        "evidence_ref": context.evidence_refs,
        "evidence_refs": context.evidence_refs,
        "entity_ref": context.entity_refs,
        "entity_refs": context.entity_refs,
        "creator_ref": context.creator_refs,
        "creator_refs": context.creator_refs,
        "version_ref": context.version_refs,
        "source_ref": context.source_refs,
        "input_refs": context.data_refs | context.version_refs | context.evidence_refs,
        "claim_ref": context.claim_refs,
        "prediction_ref": context.prediction_refs,
        "rule_ref": context.rule_refs,
    }.get(key)


__all__ = [
    "DANGEROUS_ARGUMENT_KEYS",
    "MODE_CATEGORIES",
    "FakeToolAdapterImpl",
    "ToolAuthorization",
    "ToolRegistry",
    "ToolRunContext",
]
