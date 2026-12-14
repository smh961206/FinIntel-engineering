"""Generate reproducible Stage A evidence for POC-04 without paid calls."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
from pydantic import SecretStr

from finintel_poc04.audio import AudioInspection, write_silent_pcm_wav
from finintel_poc04.client import DeepSeekClient
from finintel_poc04.contracts import ProviderContractDocument, load_contract
from finintel_poc04.isolation import (
    IsolationReport,
    RealtimeIsolationHarness,
    build_simulation_chunks,
    default_fake_provider,
)
from finintel_poc04.models import Capability, ObservationStatus
from finintel_poc04.pricing import DeepSeekPriceSnapshot

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONTRACT = ROOT / "fixtures" / "provider-contracts.json"
MINIMAL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9ZQmcAAAAASUVORK5CYII="
)


def _json_dump(path: Path, payload: object) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _write_manifest(output: Path) -> None:
    lines = []
    for path in sorted(output.iterdir()):
        if path.name == "MANIFEST.sha256" or not path.is_file():
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(f"{digest}  {path.name}")
    (output / "MANIFEST.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8")


async def run_contract_probe() -> dict[str, object]:
    requests: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        content = request.content
        path = request.url.path
        request_record: dict[str, object] = {
            "method": request.method,
            "path": path,
            "has_authorization": request.headers.get("authorization") == "Bearer test-key",
            "content_type": request.headers.get("content-type", "").split(";", maxsplit=1)[0],
        }
        if path == "/v1/tools/asr":
            request_record["multipart_has_file"] = (
                b'name="file"' in content and b"filename=" in content
            )
            requests.append(request_record)
            return httpx.Response(
                200,
                json={
                    "request_id": "mock-asr-1",
                    "text": "比亚迪本月销量同比增长。",
                    "duration_ms": 30_000,
                },
            )
        if path == "/v1/tools/ocr":
            request_record["multipart_has_purpose"] = (
                b'name="purpose"' in content and b"text_recognition" in content
            )
            request_record["multipart_has_file"] = (
                b'name="file"' in content and b"filename=" in content
            )
            requests.append(request_record)
            return httpx.Response(
                200,
                json={
                    "id": "mock-ocr-1",
                    "object": "ocr.result",
                    "created": 1,
                    "purpose": "text_recognition",
                    "page_count": 2,
                    "pages": [
                        {"index": 0, "text": "政策原文", "finish_reason": "stop"},
                        {"index": 1, "text": "图表标题", "finish_reason": "length"},
                    ],
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 20,
                        "total_tokens": 120,
                    },
                },
            )
        if path == "/chat/completions":
            body = cast(dict[str, Any], json.loads(content))
            messages = cast(list[dict[str, Any]], body["messages"])
            user_content = messages[-1]["content"]
            structured = "response_format" in body
            if structured:
                request_record["response_format"] = body["response_format"]
                system_content = str(messages[0]["content"]).lower()
                request_record["system_mentions_json"] = "json" in system_content
                requests.append(request_record)
                return httpx.Response(
                    200,
                    json={
                        "id": "mock-json-1",
                        "model": "deepseek-flash-mock",
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "headline": "收入增长但毛利率下降",
                                            "numbers": ["12.5%"],
                                        },
                                        ensure_ascii=False,
                                    )
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 120,
                            "completion_tokens": 20,
                            "total_tokens": 140,
                        },
                    },
                )
            blocks = cast(list[dict[str, Any]], user_content)
            image_url = cast(dict[str, Any], blocks[1]["image_url"])["url"]
            request_record["vision_block_count"] = len(blocks)
            request_record["image_data_url"] = str(image_url).startswith("data:image/png;base64,")
            requests.append(request_record)
            return httpx.Response(
                200,
                json={
                    "id": "mock-vision-1",
                    "model": "deepseek-flash-mock",
                    "choices": [
                        {
                            "message": {
                                "content": "图表清晰显示收入上升、毛利率下降；未识别到单位。",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 240,
                        "completion_tokens": 30,
                        "total_tokens": 270,
                    },
                },
            )
        raise AssertionError(f"unexpected mock request: {path}")

    async with DeepSeekClient(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
    ) as client:
        with tempfile.TemporaryDirectory(prefix="finintel-poc04-contract-") as raw:
            root = Path(raw)
            audio = write_silent_pcm_wav(root / "finance-30s.wav")
            image = root / "chart.png"
            image.write_bytes(MINIMAL_PNG)
            asr = await client.transcribe_wav(audio.path)
            ocr = await client.recognize_document(image)
            vision = await client.analyze_image(image, prompt="读取图表标题和数值")
            structured = await client.structured_json(
                system_prompt="Extract finance facts as JSON only.",
                user_content="收入增长12.5%，毛利率下降。",
                schema={
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["headline", "numbers"],
                    "properties": {
                        "headline": {"type": "string"},
                        "numbers": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                    },
                },
            )
    return {
        "mode": "mock_transport",
        "real_provider_called": False,
        "asr": asr.model_dump(mode="json"),
        "ocr": ocr.model_dump(mode="json"),
        "ocr_incomplete_pages": list(ocr.incomplete_pages),
        "vision": vision.model_dump(mode="json"),
        "structured": structured.model_dump(mode="json"),
        "requests": requests,
        "checks": {
            "authorization_header_present_on_every_request": all(
                bool(item["has_authorization"]) for item in requests
            ),
            "asr_multipart": bool(requests[0]["multipart_has_file"]),
            "ocr_multipart_and_purpose": bool(
                requests[1]["multipart_has_file"] and requests[1]["multipart_has_purpose"]
            ),
            "vision_data_url": bool(requests[2]["image_data_url"]),
            "structured_json_mode": requests[3]["response_format"] == {"type": "json_object"},
            "structured_schema_validated": True,
        },
    }


def _audio_result(name: str, inspection: AudioInspection) -> dict[str, object]:
    payload = inspection.to_dict()
    payload["path"] = name
    return payload


async def _run_isolation(fixture_root: Path) -> IsolationReport:
    chunks = build_simulation_chunks()
    regular = write_silent_pcm_wav(fixture_root / "regular-source.wav")
    tail = write_silent_pcm_wav(fixture_root / "tail-source.wav", duration_ms=10_000)
    for chunk in chunks:
        source = tail.path if chunk.duration_ms == 10_000 else regular.path
        target = fixture_root / (
            f"session-{chunk.session_id}-"
            f"{'tail' if chunk.duration_ms == 10_000 else 'regular'}-{chunk.sequence}.wav"
        )
        os.link(source, target)
    harness = RealtimeIsolationHarness(provider=default_fake_provider())
    return await harness.run(
        chunks,
        fixture_root=fixture_root,
        budget_wait_keys={(1, 3)},
    )


def _matrix(
    contract: ProviderContractDocument,
    probe: Mapping[str, object],
    isolation: IsolationReport,
) -> dict[str, object]:
    checks = cast(Mapping[str, object], probe["checks"])
    return {
        "provider": contract.provider,
        "contract_version": contract.version,
        "verified_docs_at": contract.verified_docs_at,
        "real_provider_called": False,
        "capabilities": [
            {
                "capability": Capability.ASR.value,
                "documented": ObservationStatus.DOCUMENTED.value,
                "mock_contract": ObservationStatus.MOCK_CONTRACT_PASSED.value
                if checks["asr_multipart"]
                else ObservationStatus.FAILED.value,
                "real_probe": ObservationStatus.NOT_RUN.value,
                "real_quality": ObservationStatus.NOT_RUN.value,
            },
            {
                "capability": Capability.OCR.value,
                "documented": ObservationStatus.DOCUMENTED.value,
                "mock_contract": ObservationStatus.MOCK_CONTRACT_PASSED.value
                if checks["ocr_multipart_and_purpose"]
                else ObservationStatus.FAILED.value,
                "real_probe": ObservationStatus.NOT_RUN.value,
                "real_quality": ObservationStatus.NOT_RUN.value,
            },
            {
                "capability": Capability.VISION.value,
                "documented": ObservationStatus.DOCUMENTED.value,
                "mock_contract": ObservationStatus.MOCK_CONTRACT_PASSED.value
                if checks["vision_data_url"]
                else ObservationStatus.FAILED.value,
                "real_probe": ObservationStatus.NOT_RUN.value,
                "real_quality": ObservationStatus.NOT_RUN.value,
            },
            {
                "capability": Capability.STRUCTURED_OUTPUT.value,
                "documented": ObservationStatus.DOCUMENTED.value,
                "mock_contract": ObservationStatus.MOCK_CONTRACT_PASSED.value
                if checks["structured_json_mode"] and checks["structured_schema_validated"]
                else ObservationStatus.FAILED.value,
                "real_probe": ObservationStatus.NOT_RUN.value,
                "real_quality": ObservationStatus.NOT_RUN.value,
            },
        ],
        "flow04_mock": isolation.model_dump(mode="json"),
    }


def _markdown(
    contract: ProviderContractDocument,
    price: DeepSeekPriceSnapshot,
    probe: Mapping[str, object],
    isolation: IsolationReport,
) -> str:
    checks = cast(Mapping[str, object], probe["checks"])
    asr_note = f"限时折扣价 {price.asr_discount_per_hour}"
    peak_rate = f"{price.flash.peak.cache_miss_input}/{price.flash.peak.output}"
    off_peak_rate = f"{price.flash.off_peak.cache_miss_input}/{price.flash.off_peak.output}"
    ocr_contract = "PASS" if checks["ocr_multipart_and_purpose"] else "FAIL"
    structured_contract = "PASS" if checks["structured_json_mode"] else "FAIL"
    return f"""# POC-04 Stage A 能力矩阵

生成时间：{datetime.now(UTC).isoformat()}

## 状态边界

- 官方文档快照：已核对（`{contract.verified_docs_at}`），版本 `{contract.version}`。
- 离线 HTTP/Fake 契约：{"通过" if all(bool(value) for value in checks.values()) else "失败"}。
- 真实 DeepSeek 调用：**NOT_RUN**。
- ASR/校对、OCR、Vision 的真实质量：**NOT_RUN**。

本报告不能把 Mock Transport 结果当作供应商账号、计费、限流或识别质量证据。

## 配置价格快照

| 能力 | 计费单位 | 当前配置值 | 备注 |
|---|---|---|---|
| ASR | CNY/小时 | {price.asr_list_per_hour} | {asr_note} |
| OCR | CNY/1,000 页 | {price.ocr_per_1000_pages} | 按成功页数 |
| Flash 高峰输入/输出 | CNY/百万 Token | {peak_rate} | 未命中/输出 |
| Flash 空闲输入/输出 | CNY/百万 Token | {off_peak_rate} | 未命中/输出 |

价格来自版本化快照，不硬编码到 adapter；真实探测仍须核对当天账单与价格变更。

## 能力矩阵

| 能力 | 文档 | Mock HTTP 契约 | 真实账号探测 | 真实质量 |
|---|---|---|---|---|
| ASR | DOCUMENTED | {"PASS" if checks["asr_multipart"] else "FAIL"} | NOT_RUN | NOT_RUN |
| OCR | DOCUMENTED | {ocr_contract} | NOT_RUN | NOT_RUN |
| Vision | DOCUMENTED | {"PASS" if checks["vision_data_url"] else "FAIL"} | NOT_RUN | NOT_RUN |
| JSON 结构化输出 | DOCUMENTED | {structured_contract} | NOT_RUN | NOT_RUN |

## FLOW-04 Mock 隔离结果

- 5 场录制侧分片：{isolation.expected_chunks}；AI 终态：{isolation.terminal_chunks}；
  显式缺失：{isolation.explicit_missing_chunks}；静默丢失：{isolation.silent_lost_chunks}。
- 全局 ASR 最大并发：{isolation.max_global_asr_concurrency}/8；
  单场最大并发：{isolation.max_per_session_asr_concurrency}/2。
- 报告 P50/P95：{isolation.p50_latency_ms}/{isolation.p95_latency_ms} ms，
  门槛 {isolation.p95_target_ms} ms，结果：{"PASS" if isolation.p95_target_met else "FAIL"}。
- 预算等待期间录制是否完整推进：{isolation.recording_completed_while_ai_budget_waiting}。
- 乱序/迟到分片：{isolation.out_of_order_chunks}/{isolation.late_chunks}。

这是毫秒级合成时序模拟，只证明状态与资源边界可测；不能替代真实 5 场或 60 段真实音频。
"""


async def generate(output: Path, contract_path: Path, *, overwrite: bool = False) -> None:
    await asyncio.to_thread(_prepare_output, output, overwrite)
    contract = load_contract(contract_path)
    probe = await run_contract_probe()
    with tempfile.TemporaryDirectory(prefix="finintel-poc04-audio-") as raw:
        audio_root = Path(raw)
        regular = write_silent_pcm_wav(audio_root / "regular-30s.wav")
        tail = write_silent_pcm_wav(audio_root / "tail-10s.wav", duration_ms=10_000)
        stereo = write_silent_pcm_wav(
            audio_root / "stereo-1s.wav",
            duration_ms=1_000,
            channels=2,
        )
        audio_contract = {
            "mode": "synthetic_silence_contract_only",
            "fixtures": {
                "regular_30s": _audio_result("regular-30s.wav", regular),
                "tail_10s": _audio_result("tail-10s.wav", tail),
                "stereo_1s": _audio_result("stereo-1s.wav", stereo),
            },
        }
    with tempfile.TemporaryDirectory(prefix="finintel-poc04-flow04-") as raw:
        isolation = await _run_isolation(Path(raw))
    matrix = _matrix(contract, probe, isolation)
    _json_dump(output / "contract-probe.json", probe)
    _json_dump(output / "audio-contract.json", audio_contract)
    _json_dump(output / "flow04-isolation.json", isolation.model_dump(mode="json"))
    _json_dump(output / "provider-capabilities.json", matrix)
    _json_dump(output / "pricing-snapshot.json", contract.price.model_dump(mode="json"))
    summary = {
        "task": "POC-04",
        "stage": "A",
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "mock_only",
        "paid_provider_called": False,
        "real_quality_verified": False,
        "mock_contract_checks": cast(Mapping[str, object], probe["checks"]),
        "flow04": isolation.model_dump(mode="json"),
        "status": "MOCK_ONLY",
        "next_gate": (
            "Explicit paid budget authorization is required before any real DeepSeek call. "
            "Real quality still requires authorized speech, finance images and human labels."
        ),
    }
    _json_dump(output / "summary.json", summary)
    (output / "capability-matrix.md").write_text(
        _markdown(contract, contract.price, probe, isolation),
        encoding="utf-8",
    )
    _write_manifest(output)


def _prepare_output(output: Path, overwrite: bool) -> None:
    if output.exists() and any(output.iterdir()) and not overwrite:
        raise FileExistsError(f"refusing to overwrite existing evidence: {output}")
    output.mkdir(parents=True, exist_ok=True)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--contract", type=Path, default=DEFAULT_CONTRACT)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args(argv)
    asyncio.run(generate(args.output, args.contract, overwrite=args.overwrite))
    print(f"MOCK_ONLY: POC-04 Stage A evidence written to {args.output}")


if __name__ == "__main__":
    main()
