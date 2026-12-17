"""Explicit opt-in paid smoke probe; this is not a quality benchmark."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import stat
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import cast

from pydantic import SecretStr

from finintel_poc04.audio import inspect_pcm_wav, sha256_file
from finintel_poc04.budget import BudgetEnvelope, BudgetLedger, ProbeJournal, call_with_reservation
from finintel_poc04.client import DeepSeekClient
from finintel_poc04.contracts import load_contract
from finintel_poc04.models import Capability

ROOT = Path(__file__).resolve().parents[1]
JOURNAL_ROOT = ROOT.parents[1] / "data" / "poc04" / "live-ledger"
CONTRACT = ROOT / "fixtures" / "provider-contracts.json"


def _read_key(path: Path) -> SecretStr:
    if not path.is_file():
        raise ValueError("API key file does not exist")
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise ValueError("API key file must not be group/world accessible")
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise ValueError("API key file is empty")
    return SecretStr(value)


async def probe(
    *,
    api_key: SecretStr,
    audio: Path,
    image: Path,
    output: Path,
    envelope: BudgetEnvelope,
) -> None:
    await asyncio.to_thread(_prepare_output, output)
    contract = load_contract(CONTRACT)
    price = contract.price
    ledger = BudgetLedger(envelope, journal=ProbeJournal(JOURNAL_ROOT))
    audio_info = inspect_pcm_wav(audio)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    results: dict[str, object] = {
        "run_id": run_id,
        "authorization_reference": envelope.authorization_reference,
        "budget_envelope": {
            "currency": envelope.currency,
            "run_cap": str(envelope.run_cap),
            "daily_cap": str(envelope.daily_cap),
            "monthly_cap": str(envelope.monthly_cap),
            "max_requests": envelope.max_requests,
        },
        "inputs": {
            "audio_sha256": audio_info.sha256,
            "audio_duration_ms": audio_info.duration_ms,
            "image_sha256": sha256_file(image),
        },
        "quality_status": "NOT_RUN",
        "results": {},
    }
    async with DeepSeekClient(api_key) as client:
        asr = await call_with_reservation(
            ledger=ledger,
            request_key=f"{run_id}:asr",
            capability=Capability.ASR,
            estimate=price.asr_cost(audio_info.duration_ms),
            operation=lambda: client.transcribe_wav(audio),
            actual_cost=lambda result: price.asr_cost(result.duration_ms),
        )
        ocr = await call_with_reservation(
            ledger=ledger,
            request_key=f"{run_id}:ocr",
            capability=Capability.OCR,
            estimate=price.ocr_cost(1),
            operation=lambda: client.recognize_document(image),
            actual_cost=lambda result: price.ocr_cost(max(1, result.page_count)),
        )
        if ocr.issues:
            results["results"] = {
                "asr": asr.model_dump(mode="json"),
                "ocr": ocr.model_dump(mode="json"),
            }
            results["quality_status"] = "OCR_REVIEW_REQUIRED"
            results["ocr_issues"] = ocr.issues
            await _save_probe(output, results, ledger, "BLOCKED_OCR")
            raise ValueError("OCR 页面异常，已保存回执并停止后续调用")
        vision_estimate = price.chat_cost(input_tokens=3_000, output_tokens=1_200)
        vision = await call_with_reservation(
            ledger=ledger,
            request_key=f"{run_id}:vision",
            capability=Capability.VISION,
            estimate=vision_estimate,
            operation=lambda: client.analyze_image(
                image,
                prompt="提取图表标题、坐标轴、单位和可清晰读取的数值；不清晰时明确说明。",
            ),
            actual_cost=lambda result: price.chat_cost(
                input_tokens=result.usage.input_tokens,
                output_tokens=result.usage.output_tokens,
            ),
        )
        structured_estimate = price.chat_cost(input_tokens=3_000, output_tokens=1_200)
        structured = await call_with_reservation(
            ledger=ledger,
            request_key=f"{run_id}:structured",
            capability=Capability.STRUCTURED_OUTPUT,
            estimate=structured_estimate,
            operation=lambda: client.structured_json(
                system_prompt="Return finance chart facts as JSON only.",
                user_content=(f"图表文字：{vision.text}\nOCR：{ocr.pages[0].text}"),
                max_tokens=1_200,
                schema={
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["headline", "numbers", "uncertainties"],
                    "properties": {
                        "headline": {"type": "string"},
                        "numbers": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "uncertainties": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                    },
                },
            ),
            actual_cost=lambda result: price.chat_cost(
                input_tokens=result.usage.input_tokens,
                output_tokens=result.usage.output_tokens,
            ),
        )
    call_results = cast(dict[str, object], results["results"])
    call_results.update(
        {
            "asr": asr.model_dump(mode="json"),
            "ocr": ocr.model_dump(mode="json"),
            "vision": vision.model_dump(mode="json"),
            "structured": structured.model_dump(mode="json"),
        }
    )
    await _save_probe(output, results, ledger, "REAL_PROBE_PASSED")


async def _save_probe(
    output: Path, results: dict[str, object], ledger: BudgetLedger, status: str
) -> None:
    snapshot = await ledger.snapshot()
    results["ledger"] = {
        "spent_estimate": str(snapshot.spent),
        "remaining": str(snapshot.remaining),
        "unknown": str(snapshot.unknown),
        "request_count": snapshot.request_count,
        "reservations": [
            {
                "request_key": item.request_key,
                "capability": item.capability.value,
                "estimate": str(item.estimate),
                "state": item.state.value,
                "actual_estimate": str(item.actual) if item.actual is not None else None,
            }
            for item in snapshot.reservations
        ],
    }
    results["status"] = status
    results["limitations"] = [
        "Four smoke calls do not establish recognition quality.",
        "Actual provider invoice reconciliation is still required.",
        "ASR quality needs 60 authorized 30-second clips and human references.",
        "OCR/Vision quality needs an authorized finance chart/document set and review.",
    ]
    (output / "live-probe.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _prepare_output(output: Path) -> None:
    if output.exists() and any(output.iterdir()):
        raise FileExistsError("refusing to overwrite an existing paid-probe directory")
    output.mkdir(parents=True, exist_ok=True)


def _decimal(name: str, raw: str) -> Decimal:
    try:
        value = Decimal(raw)
    except Exception as error:
        raise ValueError(f"{name} must be a decimal amount") from error
    return value


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approval-reference", required=True)
    parser.add_argument("--run-cap-cny", required=True)
    parser.add_argument("--daily-cap-cny", required=True)
    parser.add_argument("--monthly-cap-cny", required=True)
    parser.add_argument("--max-requests", type=int, required=True)
    parser.add_argument("--api-key-file", type=Path, required=True)
    parser.add_argument("--audio", type=Path, required=True)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if os.environ.get("POC04_ENABLE_PAID_CALLS") != "1":
        raise SystemExit("BLOCKED: set POC04_ENABLE_PAID_CALLS=1 only after explicit approval")
    envelope = BudgetEnvelope(
        authorization_reference=args.approval_reference,
        currency="CNY",
        run_cap=_decimal("run cap", args.run_cap_cny),
        daily_cap=_decimal("daily cap", args.daily_cap_cny),
        monthly_cap=_decimal("monthly cap", args.monthly_cap_cny),
        max_requests=args.max_requests,
    )
    asyncio.run(
        probe(
            api_key=_read_key(args.api_key_file),
            audio=args.audio,
            image=args.image,
            output=args.output,
            envelope=envelope,
        )
    )
    print(f"REAL_PROBE_PASSED: evidence written to {args.output}")


if __name__ == "__main__":
    main()
