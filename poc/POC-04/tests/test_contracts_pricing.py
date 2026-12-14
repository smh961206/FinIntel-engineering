from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from finintel_poc04.contracts import load_contract

ROOT = Path(__file__).resolve().parents[1]


def test_documented_capabilities_and_price_snapshot_load() -> None:
    contract = load_contract(ROOT / "fixtures" / "provider-contracts.json")

    assert {item.capability.value for item in contract.capabilities} == {
        "asr",
        "ocr",
        "vision",
        "structured_output",
    }
    assert contract.price.currency == "CNY"


def test_decimal_cost_estimates_use_conservative_asr_rate() -> None:
    price = load_contract(ROOT / "fixtures" / "provider-contracts.json").price

    assert price.asr_cost(30_000) == Decimal("0.0065")
    assert price.asr_cost(30_001).quantize(Decimal("0.00000001")) == Decimal("0.00671667")
    assert price.ocr_cost(2) == Decimal("0.0030")
    assert price.chat_cost(input_tokens=1_000_000, output_tokens=1_000_000) == Decimal("10")
