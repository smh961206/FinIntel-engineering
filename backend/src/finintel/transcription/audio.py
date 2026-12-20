"""封存音频的完整性与 ASR 输入身份。"""

import hashlib
import json
import struct
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from finintel.ai.models import ASRRequest


@dataclass(frozen=True, slots=True)
class AudioSegment:
    run_id: UUID
    seq: int
    start_ms: int
    sample_count: int
    sha256: str

    def __post_init__(self) -> None:
        if self.seq < 0 or self.start_ms < 0 or not 0 < self.sample_count <= 120 * 16000:
            raise ValueError("音频序号、偏移或样本数越界")
        if len(self.sha256) != 64 or len(bytes.fromhex(self.sha256)) != 32:
            raise ValueError("音频哈希无效")

    @property
    def end_ms(self) -> int:
        return self.start_ms + (self.sample_count + 15) // 16

    @classmethod
    def from_wav(
        cls, wav_bytes: bytes, *, run_id: UUID, seq: int, start_ms: int, sample_count: int
    ) -> "AudioSegment":
        # 只接受录制 Worker 重新封装的规范 44 字节头。wave.getsampwidth()
        # 会将 12 位音频也向上取整到两个字节，不能作为 PCM16 的唯一依据。
        if not 0 < sample_count <= 120 * 16000 or len(wav_bytes) != 44 + sample_count * 2:
            raise ValueError("WAV 样本计数不一致或越界")
        header = struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            len(wav_bytes) - 8,
            b"WAVE",
            b"fmt ",
            16,
            1,
            1,
            16000,
            32000,
            2,
            16,
            b"data",
            sample_count * 2,
        )
        if not wav_bytes.startswith(header):
            raise ValueError("需要录制 Worker 封存的单声道 16 kHz PCM16 WAV")
        return cls(run_id, seq, start_ms, sample_count, hashlib.sha256(wav_bytes).hexdigest())

    def request(
        self,
        *,
        audio_ref: str,
        preprocessing_version: str,
        provider_config_hash: str,
        generation: int,
        timeout_seconds: float,
    ) -> "ASRRequest":
        """由外层任务提供已授权的媒体引用及包含供应商和模型的配置摘要。"""
        if (
            not all(s.strip() for s in (audio_ref, preprocessing_version, provider_config_hash))
            or generation < 0
        ):
            raise ValueError("ASR 输入配置不完整")
        identity = json.dumps(
            [
                "asr-v1",
                str(self.run_id),
                self.seq,
                self.sha256,
                preprocessing_version,
                provider_config_hash,
                generation,
            ],
            separators=(",", ":"),
        )
        # 授权 Collector 导入任务调度时不应加载依赖该调度器的 AI 运行时。
        from finintel.ai.models import ASRRequest

        metadata: dict[str, str | int] = {"sample_count": self.sample_count, "sha256": self.sha256}
        if preprocessing_version != "pcm16-v1":
            metadata["preprocessing"] = preprocessing_version
        return ASRRequest(
            request_key=hashlib.sha256(identity.encode()).hexdigest(),
            audio_ref=audio_ref,
            media_type="audio/wav",
            timeout_seconds=timeout_seconds,
            metadata=metadata,
        )
