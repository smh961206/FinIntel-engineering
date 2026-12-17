import asyncio
import json
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from finintel_poc04.audio import write_silent_pcm_wav
from finintel_poc04.budget import BudgetEnvelope
from finintel_poc04.live_probe import probe
from finintel_poc04.models import AsrResult, OcrPage, OcrResult
from pydantic import SecretStr


def test_ocr_empty_document_and_unknown_finish() -> None:
    result = OcrResult(request_id="fake", purpose="test", pages=(), elapsed_ms=1)
    assert result.issues == ("no_pages",)
    assert OcrPage(index=0, text="0", finish_reason="stop").complete
    assert OcrPage(index=0, text="0", finish_reason="other").issues == ("unknown_finish",)


@pytest.mark.parametrize(
    ("text", "finish", "issue"), [(" \t\n\u200b", "stop", "empty"), ("部分", "length", "truncated")]
)
def test_ocr_stops_after_settlement(tmp_path: Path, text: str, finish: str, issue: str) -> None:
    audio = write_silent_pcm_wav(tmp_path / "sample.wav")
    image = tmp_path / "test.png"
    image.write_bytes(b"fake")
    output = tmp_path / "probe"
    with (
        patch("finintel_poc04.live_probe.JOURNAL_ROOT", tmp_path / "ledger"),
        patch("finintel_poc04.live_probe.DeepSeekClient") as factory,
    ):
        client = factory.return_value.__aenter__.return_value
        client.transcribe_wav = AsyncMock(
            return_value=AsrResult(
                request_id="fake",
                text="测试",
                duration_ms=audio.duration_ms,
                source_sha256=audio.sha256,
                elapsed_ms=1,
            )
        )
        client.recognize_document = AsyncMock(
            return_value=OcrResult(
                request_id="fake",
                purpose="test",
                pages=(
                    OcrPage(index=0, text="第一页", finish_reason="stop"),
                    OcrPage(index=1, text=text, finish_reason=finish),
                ),
                elapsed_ms=1,
            )
        )
        with pytest.raises(ValueError, match="OCR 页面异常"):
            asyncio.run(
                probe(
                    api_key=SecretStr("fake"),
                    audio=audio.path,
                    image=image,
                    output=output,
                    envelope=BudgetEnvelope(
                        authorization_reference="fake",
                        currency="CNY",
                        run_cap=Decimal(1),
                        daily_cap=Decimal(5),
                        monthly_cap=Decimal(20),
                        max_requests=4,
                    ),
                )
            )
        client.analyze_image.assert_not_called()
        client.structured_json.assert_not_called()
    record = json.loads((output / "live-probe.json").read_text())
    assert record["status"] == "BLOCKED_OCR"
    assert record["ocr_issues"] == ["1:" + issue]
    assert record["results"]["ocr"]["pages"][1]["text"] == text
    assert record["ledger"]["request_count"] == 2
    assert Decimal(record["ledger"]["unknown"]) == 0
    assert Decimal(record["ledger"]["spent_estimate"]) > 0
