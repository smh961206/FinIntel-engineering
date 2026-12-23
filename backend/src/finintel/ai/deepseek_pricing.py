"""DeepSeek Token 价目、分时归属与缓存用量计价。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_CEILING, Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from finintel.ai.service_policy import MoneyText

PositiveMoney = Annotated[MoneyText, Field(gt=0, max_digits=24, decimal_places=8)]
TimeBand = Literal[
    "peak",
    "off_peak",
    "boundary_upper_bound",
    "before_effective_upper_bound",
]
CacheBasis = Literal["reported", "miss_upper_bound"]
CostQuality = Literal["reported", "estimated"]

_CLOCK = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_MICROSECOND = timedelta(microseconds=1)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("计价时间必须包含时区")
    return value.astimezone(UTC)


class PeakWindow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    start: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    end: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")

    @model_validator(mode="after")
    def ordered(self) -> PeakWindow:
        if time.fromisoformat(self.start) >= time.fromisoformat(self.end):
            raise ValueError("高峰时段的开始时间必须早于结束时间")
        return self


class ChatTokenPrice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    cache_hit_input_per_million: PositiveMoney
    cache_miss_input_per_million: PositiveMoney
    output_per_million: PositiveMoney


class ChatTokenTariff(BaseModel):
    """一个已发布版本使用的完整价目；生效时间之后立即按该表计价。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    effective_from: AwareDatetime
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    peak_weekdays: tuple[int, ...] = (1, 2, 3, 4, 5)
    peak_windows: tuple[PeakWindow, ...] = Field(min_length=1, max_length=12)
    public_holidays: tuple[date, ...] = Field(default=(), max_length=400)
    peak: ChatTokenPrice
    off_peak: ChatTokenPrice

    @field_validator("peak_weekdays")
    @classmethod
    def valid_weekdays(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if not value or any(day < 1 or day > 7 for day in value):
            raise ValueError("高峰星期必须是 1 到 7 的 ISO 星期编号")
        if value != tuple(sorted(set(value))):
            raise ValueError("高峰星期必须按周一至周日升序且不能重复")
        return value

    @field_validator("public_holidays")
    @classmethod
    def sorted_holidays(cls, value: tuple[date, ...]) -> tuple[date, ...]:
        if value != tuple(sorted(set(value))):
            raise ValueError("法定节假日必须按日期升序且不能重复")
        return value

    @model_validator(mode="after")
    def coherent_prices_and_windows(self) -> ChatTokenTariff:
        previous_end: time | None = None
        for window in self.peak_windows:
            start = time.fromisoformat(window.start)
            end = time.fromisoformat(window.end)
            if previous_end is not None and start < previous_end:
                raise ValueError("高峰时段不能重叠且必须按时间升序")
            previous_end = end
        if self.off_peak.cache_hit_input_per_million > self.peak.cache_hit_input_per_million:
            raise ValueError("空闲时段缓存命中输入价不能高于高峰时段")
        if self.off_peak.cache_miss_input_per_million > self.peak.cache_miss_input_per_million:
            raise ValueError("空闲时段缓存未命中输入价不能高于高峰时段")
        if self.off_peak.output_per_million > self.peak.output_per_million:
            raise ValueError("空闲时段输出价不能高于高峰时段")
        for tier in (self.peak, self.off_peak):
            if tier.cache_hit_input_per_million > tier.cache_miss_input_per_million:
                raise ValueError("缓存命中输入价不能高于缓存未命中输入价")
        return self

    def is_peak(self, moment: datetime) -> bool:
        local = _as_utc(moment).astimezone(_SHANGHAI)
        if local.date() in self.public_holidays:
            return False
        if local.isoweekday() not in self.peak_weekdays:
            return False
        clock = local.time().replace(tzinfo=None)
        return any(
            time.fromisoformat(window.start) <= clock < time.fromisoformat(window.end)
            for window in self.peak_windows
        )

    def enclosing_band(self, sent_at: datetime, received_at: datetime) -> TimeBand:
        """仅在整个请求区间都能确定属于同一时段时采用分时价。

        官方价格页尚未说明跨峰谷请求按发送、完成还是其他时间归属。因此跨任何
        实际价格切换点的请求都采用高峰上限；这也覆盖超长请求跨过完整高峰再回到
        空闲时段的情况。
        """

        start = _as_utc(sent_at)
        end = _as_utc(received_at)
        if end < start:
            raise ValueError("响应接收时间不能早于请求发送时间")
        if start < _as_utc(self.effective_from):
            return "before_effective_upper_bound"
        start_local = start.astimezone(_SHANGHAI)
        end_local = end.astimezone(_SHANGHAI)
        local_day = start_local.date()
        while local_day <= end_local.date():
            clock_points = {time(0, 0)}
            for window in self.peak_windows:
                clock_points.add(time.fromisoformat(window.start))
                clock_points.add(time.fromisoformat(window.end))
            for point in clock_points:
                boundary = datetime.combine(local_day, point, tzinfo=_SHANGHAI).astimezone(UTC)
                if start < boundary <= end and self.is_peak(
                    boundary - _MICROSECOND
                ) != self.is_peak(boundary):
                    return "boundary_upper_bound"
            local_day += timedelta(days=1)
        return "peak" if self.is_peak(start) else "off_peak"


@dataclass(frozen=True, slots=True)
class ChatCost:
    amount: Decimal
    band: TimeBand
    cache_basis: CacheBasis
    quality: CostQuality
    cache_hit_input_tokens: int
    cache_miss_input_tokens: int
    output_tokens: int


def calculate_chat_cost(
    tariff: ChatTokenTariff,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_hit_input_tokens: int | None,
    cache_miss_input_tokens: int | None,
    sent_at: datetime,
    received_at: datetime,
) -> ChatCost:
    """按已报告分类用量计算；无法证明低价时回退高峰、全部未命中上限。"""

    if input_tokens < 0 or output_tokens < 0:
        raise ValueError("Token 用量不能为负数")
    band = tariff.enclosing_band(sent_at, received_at)
    classified = (
        cache_hit_input_tokens is not None
        and cache_miss_input_tokens is not None
        and cache_hit_input_tokens >= 0
        and cache_miss_input_tokens >= 0
        and cache_hit_input_tokens + cache_miss_input_tokens == input_tokens
    )
    upper_bound = band in {"boundary_upper_bound", "before_effective_upper_bound"}
    if classified and not upper_bound:
        hit_tokens = int(cache_hit_input_tokens or 0)
        miss_tokens = int(cache_miss_input_tokens or 0)
        basis: CacheBasis = "reported"
        quality: CostQuality = "reported"
        tier = tariff.peak if band == "peak" else tariff.off_peak
    else:
        hit_tokens = 0
        miss_tokens = input_tokens
        basis = "miss_upper_bound"
        quality = "estimated"
        tier = tariff.peak
    amount = (
        hit_tokens * tier.cache_hit_input_per_million
        + miss_tokens * tier.cache_miss_input_per_million
        + output_tokens * tier.output_per_million
    ) / Decimal("1000000")
    return ChatCost(
        amount=amount.quantize(Decimal("0.00000001"), rounding=ROUND_CEILING),
        band=band,
        cache_basis=basis,
        quality=quality,
        cache_hit_input_tokens=hit_tokens,
        cache_miss_input_tokens=miss_tokens,
        output_tokens=output_tokens,
    )
