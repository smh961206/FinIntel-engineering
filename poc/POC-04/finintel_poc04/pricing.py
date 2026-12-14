"""Versioned Decimal price snapshots and conservative request estimates."""

from __future__ import annotations

import math
from decimal import Decimal

from pydantic import Field, model_validator

from finintel_poc04.models import StrictModel


class TokenRates(StrictModel):
    cache_hit_input: Decimal = Field(ge=0)
    cache_miss_input: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)


class ChatPrice(StrictModel):
    peak: TokenRates
    off_peak: TokenRates


class DeepSeekPriceSnapshot(StrictModel):
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    pricing_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    source_url: str
    asr_list_per_hour: Decimal = Field(gt=0)
    asr_discount_per_hour: Decimal | None = Field(default=None, gt=0)
    ocr_per_1000_pages: Decimal = Field(gt=0)
    flash: ChatPrice
    asr_concurrency: int = Field(gt=0)
    ocr_concurrency: int = Field(gt=0)
    flash_concurrency: int = Field(gt=0)

    @model_validator(mode="after")
    def discount_not_above_list(self) -> DeepSeekPriceSnapshot:
        if (
            self.asr_discount_per_hour is not None
            and self.asr_discount_per_hour > self.asr_list_per_hour
        ):
            raise ValueError("ASR discount price cannot exceed list price")
        return self

    def asr_cost(
        self,
        duration_ms: int,
        *,
        conservative: bool = True,
    ) -> Decimal:
        if duration_ms <= 0:
            raise ValueError("duration_ms must be positive")
        billed_seconds = math.ceil(duration_ms / 1000)
        rate = self.asr_list_per_hour if conservative else self.asr_discount_per_hour
        if rate is None:
            rate = self.asr_list_per_hour
        return rate * Decimal(billed_seconds) / Decimal(3600)

    def ocr_cost(self, pages: int, *, conservative: bool = True) -> Decimal:
        del conservative
        if pages <= 0:
            raise ValueError("pages must be positive")
        return self.ocr_per_1000_pages * Decimal(pages) / Decimal(1000)

    def chat_cost(
        self,
        *,
        input_tokens: int,
        output_tokens: int,
        cache_hit: bool = False,
        off_peak: bool = False,
    ) -> Decimal:
        if input_tokens < 0 or output_tokens < 0:
            raise ValueError("token counts cannot be negative")
        rates = self.flash.off_peak if off_peak else self.flash.peak
        input_rate = rates.cache_hit_input if cache_hit else rates.cache_miss_input
        return (
            input_rate * Decimal(input_tokens) + rates.output * Decimal(output_tokens)
        ) / Decimal(1_000_000)
