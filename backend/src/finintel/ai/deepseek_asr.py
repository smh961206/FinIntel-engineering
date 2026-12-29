"""基于 POC-04 已实测的 ASR 合约，读取经过任务授权的封存 WAV。"""

import asyncio
import math
import os
import re
import stat
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from email.utils import parsedate_to_datetime
from pathlib import Path
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from finintel.ai.errors import FailureStage, ProviderCallError
from finintel.ai.models import ASRRequest, ASRResponse, ProviderEstimate, ProviderUsage
from finintel.recording.access import lock_fd
from finintel.recording.diagnostics import _folder
from finintel.transcription.audio import AudioSegment
from finintel.transcription.quality import enhance_pcm16

_ENDPOINT = "https://api.deepseek.com/v1/tools/asr"
_MAX_RESPONSE = 1024 * 1024


class _Response(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)

    request_id: str = Field(min_length=1, max_length=256)
    text: str
    duration_ms: int = Field(gt=0, le=120000)


def _empty_quality(data: bytes, digest: str) -> dict[str, object]:
    """只在本地比较候选，首调证据始终描述已发送的原始 WAV。"""
    candidate, measured = enhance_pcm16(data)
    return {
        "rms_dbfs": measured.rms_dbfs,
        "peak_dbfs": measured.peak_dbfs,
        "gain_db": 0.0,
        "request_sha256": digest,
        "gain_changes_pcm": candidate != data,
    }


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        delay = (
            float(value)
            if value.isdecimal()
            else (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
        )
    except (ValueError, TypeError, OverflowError):
        return None
    return max(0.0, delay) if math.isfinite(delay) else None


class DeepSeekASRProvider:
    provider_name = "deepseek"

    def __init__(
        self,
        media_root: Path,
        api_key: SecretStr,
        *,
        rate_per_hour: Decimal,
        price_version: str,
        preprocessing: str = "pcm16-v1",
        endpoint: str = _ENDPOINT,
        model_id: str = "deepseek-tools-asr",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key.get_secret_value() or not media_root.is_absolute():
            raise ValueError("缺少 ASR 凭据或媒体目录")
        if not rate_per_hour.is_finite() or rate_per_hour <= 0 or not price_version.strip():
            raise ValueError("需要明确的 ASR 价格快照")
        if endpoint != _ENDPOINT or model_id != "deepseek-tools-asr":
            raise ValueError("ASR 接口或模型未经批准")
        self.endpoint = endpoint
        self.model_id = model_id
        self.media_root = media_root
        self.rate_per_hour = rate_per_hour
        self.price_version = price_version
        if preprocessing not in {"pcm16-v1", "gain-v1"}:
            raise ValueError("未知音频预处理版本")
        self.preprocessing = preprocessing
        self.client = httpx.AsyncClient(
            transport=transport,
            headers={"Authorization": f"Bearer {api_key.get_secret_value()}"},
            follow_redirects=False,
            trust_env=False,
        )

    async def close(self) -> None:
        await self.client.aclose()

    def _input(self, request: ASRRequest) -> tuple[str, int]:
        digest = request.metadata.get("sha256")
        samples = request.metadata.get("sample_count")
        if (
            request.media_type != "audio/wav"
            or not request.audio_ref.startswith("artifact:")
            or not isinstance(digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            or type(samples) is not int
            or not 0 < samples <= 120 * 16000
            or request.metadata.get("preprocessing", "pcm16-v1") not in ("pcm16-v1", "gain-v1")
        ):
            raise ProviderCallError(
                "ASR_MEDIA_INVALID",
                "音频输入无效",
                stage=FailureStage.BEFORE_SEND,
                retryable=False,
            )
        return digest, samples

    def _cost(self, seconds: Decimal) -> Decimal:
        amount = seconds.to_integral_value(rounding=ROUND_CEILING) * self.rate_per_hour / 3600
        return amount.quantize(Decimal("0.00000001"), rounding=ROUND_CEILING)

    def estimate_asr(self, request: ASRRequest) -> ProviderEstimate:
        _, samples = self._input(request)
        return ProviderEstimate(
            amount=self._cost(Decimal(samples) / 16000),
            currency="CNY",
            pricing_snapshot={
                "price_version": self.price_version,
                "rate_per_hour": str(self.rate_per_hour),
                "billing_unit": "ceil_second",
                "source": "approved_price_snapshot",
            },
        )

    def _read(self, digest: str, samples: int) -> bytes:
        size = 44 + samples * 2
        with _folder(self.media_root / "audio" / digest[:2]) as folder:
            fd = os.open(
                digest + ".wav", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder
            )
            with os.fdopen(fd, "rb") as stream:
                lock_fd(fd)
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                    raise ValueError("音频文件类型或大小不符")
                data = stream.read(size + 1)
        audio = AudioSegment.from_wav(
            data, run_id=UUID(int=0), seq=0, start_ms=0, sample_count=samples
        )
        if audio.sha256 != digest:
            raise ValueError("音频摘要不符")
        return data

    async def transcribe(self, request: ASRRequest) -> ASRResponse:
        digest, samples = self._input(request)
        try:
            data = await asyncio.to_thread(self._read, digest, samples)
            quality = None
            if request.metadata.get("preprocessing") == "gain-v1":
                data, measured = await asyncio.to_thread(enhance_pcm16, data)
                quality = asdict(measured)
        except (OSError, ValueError) as exc:
            raise ProviderCallError(
                "ASR_MEDIA_INVALID",
                "封存音频无法读取或核验",
                stage=FailureStage.BEFORE_SEND,
                retryable=False,
            ) from exc
        try:
            async with self.client.stream(
                "POST",
                self.endpoint,
                files={"file": ("audio.wav", data, "audio/wav")},
                timeout=request.timeout_seconds,
            ) as response:
                status = response.status_code
                if status == 429:
                    retry_after = _retry_after(response.headers.get("Retry-After"))
                    raise ProviderCallError(
                        "ASR_RATE_LIMITED",
                        "识别服务限流",
                        stage=FailureStage.BEFORE_SEND,
                        retryable=retry_after is None or retry_after <= 30 * 86400,
                        retry_after_seconds=retry_after,
                    )
                if not response.is_success:
                    # 仅已明确拒绝的请求可释放预留；服务异常不能假设未扣费。
                    rejected = status in (400, 401, 402, 403, 413)
                    raise ProviderCallError(
                        "ASR_HTTP_REJECTED" if rejected else "ASR_HTTP_UNKNOWN",
                        "识别服务返回异常状态",
                        stage=FailureStage.BEFORE_SEND if rejected else FailureStage.AFTER_SEND,
                        retryable=not rejected,
                        cost_unknown=not rejected,
                    )
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > _MAX_RESPONSE:
                        raise ValueError("识别响应超限")
                    body.extend(chunk)
                parsed = _Response.model_validate_json(bytes(body))
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise ProviderCallError(
                "ASR_CONNECT_FAILED",
                "识别服务连接失败",
                stage=FailureStage.BEFORE_SEND,
                retryable=True,
            ) from exc
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            raise ProviderCallError(
                "ASR_RESPONSE_UNKNOWN",
                "识别响应无法确认",
                stage=FailureStage.AFTER_SEND,
                retryable=True,
                cost_unknown=True,
            ) from exc

        seconds = Decimal(samples) / 16000
        reported = Decimal(parsed.duration_ms) / 1000
        if quality is None and not parsed.text.strip():
            quality = await asyncio.to_thread(_empty_quality, data, digest)
        # 输入时长来自封存 PCM，计价使用供应商报告的音频时长。
        # 报告时长超出预留计价范围时须对账，不能将其改成输入时长。
        cost = self._cost(reported)
        if abs(reported - seconds) > 1 or cost > self._cost(seconds):
            raise ProviderCallError(
                "ASR_DURATION_UNKNOWN",
                "识别时长与预留费用不一致",
                stage=FailureStage.AFTER_SEND,
                retryable=False,
                cost_unknown=True,
            )
        return ASRResponse(
            text=parsed.text,
            duration_seconds=seconds,
            provider_request_id=parsed.request_id,
            usage=ProviderUsage(audio_seconds=reported, requests=1),
            actual_cost=cost,
            cost_currency="CNY",
            simulated=False,
            audio_quality=quality,
        )
