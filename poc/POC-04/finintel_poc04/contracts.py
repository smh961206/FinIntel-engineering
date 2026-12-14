"""Versioned provider documentation and price snapshot."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import Field

from finintel_poc04.models import Capability, StrictModel
from finintel_poc04.pricing import DeepSeekPriceSnapshot


class CapabilityContract(StrictModel):
    capability: Capability
    transport: str
    endpoint: str | None = None
    documented_limit: str
    real_quality_gate: str


class ProviderContractDocument(StrictModel):
    version: str
    provider: str
    verified_docs_at: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    source_urls: tuple[str, ...]
    capabilities: tuple[CapabilityContract, ...]
    price: DeepSeekPriceSnapshot


def load_contract(path: Path) -> ProviderContractDocument:
    return ProviderContractDocument.model_validate_json(path.read_text(encoding="utf-8"))


def dump_contract(document: ProviderContractDocument, path: Path) -> None:
    path.write_text(
        json.dumps(document.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
