import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from finintel.ai import service_runtime
from finintel.ai.deepseek_pricing import (
    ChatTokenPrice,
    ChatTokenTariff,
    PeakWindow,
    calculate_chat_cost,
)
from finintel.ai.service_runtime import (
    RuntimeServiceValues,
    StoredRuntimeVersion,
    latest,
    save_version,
    stored_version_payload,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _local(
    year: int, month: int, day: int, hour: int, minute: int = 0, second: int = 0, micro: int = 0
) -> datetime:
    return datetime(year, month, day, hour, minute, second, micro, tzinfo=SHANGHAI).astimezone(UTC)


def _tariff() -> ChatTokenTariff:
    return ChatTokenTariff.model_validate(
        {
            "effective_from": "2026-01-01T00:00:00+08:00",
            "timezone": "Asia/Shanghai",
            "peak_weekdays": [1, 2, 3, 4, 5],
            "peak_windows": [
                {"start": "09:00", "end": "12:00"},
                {"start": "14:00", "end": "18:00"},
            ],
            "public_holidays": ["2026-10-01"],
            "peak": {
                "cache_hit_input_per_million": "0.04",
                "cache_miss_input_per_million": "2",
                "output_per_million": "8",
            },
            "off_peak": {
                "cache_hit_input_per_million": "0.02",
                "cache_miss_input_per_million": "1",
                "output_per_million": "4",
            },
        }
    )


def test_weekday_weekend_holiday_and_boundary_bands() -> None:
    tariff = _tariff()

    assert tariff.enclosing_band(_local(2026, 12, 21, 10), _local(2026, 12, 21, 10, 0, 1)) == "peak"
    assert (
        tariff.enclosing_band(_local(2026, 12, 21, 12), _local(2026, 12, 21, 12, 0, 1))
        == "off_peak"
    )
    assert (
        tariff.enclosing_band(_local(2026, 12, 26, 10), _local(2026, 12, 26, 10, 0, 1))
        == "off_peak"
    )
    assert (
        tariff.enclosing_band(_local(2026, 10, 1, 10), _local(2026, 10, 1, 10, 0, 1)) == "off_peak"
    )
    assert (
        tariff.enclosing_band(
            _local(2026, 12, 21, 11, 59, 59, 900_000),
            _local(2026, 12, 21, 12, 0, 0, 100_000),
        )
        == "boundary_upper_bound"
    )
    # 首尾都在空闲时段也可能跨过完整高峰，不能只看两个端点。
    assert (
        tariff.enclosing_band(_local(2026, 12, 21, 8), _local(2026, 12, 21, 19))
        == "boundary_upper_bound"
    )
    assert (
        tariff.enclosing_band(_local(2025, 12, 31, 10), _local(2025, 12, 31, 10, 0, 1))
        == "before_effective_upper_bound"
    )


def test_reported_cache_split_uses_peak_and_off_peak_prices() -> None:
    tariff = _tariff()
    common = {
        "input_tokens": 1_000_000,
        "output_tokens": 100_000,
        "cache_hit_input_tokens": 250_000,
        "cache_miss_input_tokens": 750_000,
    }
    peak = calculate_chat_cost(
        tariff,
        **common,
        sent_at=_local(2026, 12, 21, 10),
        received_at=_local(2026, 12, 21, 10, 0, 1),
    )
    assert peak.amount == Decimal("2.31000000")
    assert (peak.band, peak.cache_basis, peak.quality) == ("peak", "reported", "reported")
    off_peak = calculate_chat_cost(
        tariff,
        **common,
        sent_at=_local(2026, 12, 21, 13),
        received_at=_local(2026, 12, 21, 13, 0, 1),
    )
    assert off_peak.amount == Decimal("1.15500000")
    assert (off_peak.band, off_peak.cache_basis, off_peak.quality) == (
        "off_peak",
        "reported",
        "reported",
    )


def test_boundary_and_missing_cache_are_conservative_estimated_upper_bounds() -> None:
    tariff = _tariff()
    boundary = calculate_chat_cost(
        tariff,
        input_tokens=1_000_000,
        output_tokens=100_000,
        cache_hit_input_tokens=250_000,
        cache_miss_input_tokens=750_000,
        sent_at=_local(2026, 12, 21, 11, 59, 59),
        received_at=_local(2026, 12, 21, 12, 0, 1),
    )
    assert boundary.amount == Decimal("2.80000000")
    assert (boundary.band, boundary.cache_basis, boundary.quality) == (
        "boundary_upper_bound",
        "miss_upper_bound",
        "estimated",
    )
    missing = calculate_chat_cost(
        tariff,
        input_tokens=1_000_000,
        output_tokens=100_000,
        cache_hit_input_tokens=None,
        cache_miss_input_tokens=None,
        sent_at=_local(2026, 12, 21, 10),
        received_at=_local(2026, 12, 21, 10, 0, 1),
    )
    assert missing.amount == Decimal("2.80000000")
    assert (missing.cache_basis, missing.quality) == ("miss_upper_bound", "estimated")
    inconsistent = calculate_chat_cost(
        tariff,
        input_tokens=1_000_000,
        output_tokens=100_000,
        cache_hit_input_tokens=250_000,
        cache_miss_input_tokens=1,
        sent_at=_local(2026, 12, 21, 10),
        received_at=_local(2026, 12, 21, 10, 0, 1),
    )
    assert inconsistent.amount == Decimal("2.80000000")
    assert inconsistent.quality == "estimated"


def test_tariff_rejects_overlap_invalid_discounts_and_round_trips() -> None:
    data = _tariff().model_dump(mode="json")
    assert ChatTokenTariff.model_validate(data) == _tariff()
    invalid_overlap = {
        **data,
        "peak_windows": [
            {"start": "09:00", "end": "12:00"},
            {"start": "11:00", "end": "14:00"},
        ],
    }
    with pytest.raises(ValidationError):
        ChatTokenTariff.model_validate(invalid_overlap)
    with pytest.raises(ValidationError):
        ChatTokenTariff.model_validate(
            {**data, "off_peak": {**data["off_peak"], "output_per_million": "9"}}
        )
    with pytest.raises(ValidationError):
        ChatTokenTariff.model_validate(
            {**data, "peak": {**data["peak"], "cache_hit_input_per_million": "3"}}
        )
    with pytest.raises(ValidationError):
        PeakWindow(start="12:00", end="12:00")
    with pytest.raises(ValidationError):
        ChatTokenPrice.model_validate(
            {
                "cache_hit_input_per_million": "1",
                "cache_miss_input_per_million": "2",
                "output_per_million": "0",
            }
        )


def test_runtime_values_bind_peak_upper_bound_to_tariff() -> None:
    values = RuntimeServiceValues(
        endpoint="https://api.deepseek.com/chat/completions",
        model_id="deepseek-flash",
        price_version="deepseek-2026-12-23",
        input_per_million="2",
        output_per_million="8",
        tariff=_tariff(),
    )
    assert values.tariff == _tariff()
    with pytest.raises(ValidationError):
        RuntimeServiceValues.model_validate({**values.model_dump(), "input_per_million": "1"})
    with pytest.raises(ValidationError):
        RuntimeServiceValues(
            endpoint="https://api.deepseek.com/v1/tools/asr",
            model_id="deepseek-tools-asr",
            price_version="asr-v1",
            rate_per_hour="0.5",
            preprocessing="pcm16-v1",
            tariff=_tariff(),
        )


def test_persisted_runtime_version_stays_readable_by_legacy_worker() -> None:
    values = RuntimeServiceValues(
        endpoint="https://api.deepseek.com/chat/completions",
        model_id="deepseek-flash",
        price_version="deepseek-2026-12-23",
        input_per_million="2",
        output_per_million="8",
        tariff=_tariff(),
    )
    version = StoredRuntimeVersion(
        key="deepseek.flash",
        revision=2,
        published_at=datetime(2026, 12, 23, tzinfo=UTC),
        values=values,
    )
    payload = stored_version_payload(version)
    stored_values = payload["values"]
    assert isinstance(stored_values, dict)
    assert "tariff" not in stored_values
    assert stored_values["input_per_million"] == "2"
    assert stored_values["output_per_million"] == "8"
    assert StoredRuntimeVersion.model_validate(payload).values.tariff is None


def test_tariff_is_saved_and_loaded_as_a_version_bound_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = RuntimeServiceValues(
        endpoint="https://api.deepseek.com/chat/completions",
        model_id="deepseek-flash",
        price_version="deepseek-2026-12-23",
        input_per_million="2",
        output_per_million="8",
        tariff=_tariff(),
    )
    version = StoredRuntimeVersion(
        key="deepseek.flash",
        revision=2,
        published_at=datetime(2026, 12, 23, tzinfo=UTC),
        values=values,
    )
    saved: dict[str, dict[str, object]] = {}

    class Capture:
        def __init__(self) -> None:
            self.added: list[object] = []

        def add(self, value: object) -> None:
            self.added.append(value)

    async def capture_set(_db: object, name: str, value: dict[str, object]) -> None:
        saved[name] = value

    monkeypatch.setattr(service_runtime, "_set", capture_set)
    capture = Capture()
    asyncio.run(save_version(capture, version))  # type: ignore[arg-type]
    published = saved["external_services.runtime.deepseek.flash.published"]
    published_values = published["values"]
    assert isinstance(published_values, dict)
    assert "tariff" not in published_values
    tariff_payload = saved["external_services.runtime.deepseek.flash.tariff.2"]
    assert tariff_payload == _tariff().model_dump(mode="json")
    settings = [item for item in capture.added if type(item).__name__ == "Setting"]
    assert len(settings) == 1
    assert "tariff" not in settings[0].value["values"]  # type: ignore[attr-defined]

    async def lookup(_db: object, name: str) -> dict[str, object] | None:
        if name == "external_services.runtime.deepseek.flash.published":
            return published
        if name == "external_services.runtime.deepseek.flash.tariff.2":
            return tariff_payload
        return None

    monkeypatch.setattr(service_runtime, "_setting", lookup)
    loaded = asyncio.run(latest(None, "deepseek.flash"))  # type: ignore[arg-type]
    assert loaded is not None
    assert loaded.values.tariff == _tariff()
