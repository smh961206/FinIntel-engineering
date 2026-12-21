"""ADR-180 本机只读分片强制对齐。模型只接收已登记文本与对应 WAV，不生成新文本。"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import tempfile
import time
import wave
from pathlib import Path
from typing import Any
from uuid import UUID

MODEL_REV = "a4aaeec0636e6fef84abdcbe3544cb2bf7e9f6fb"
ROOT = Path(__file__).resolve().parents[1] / "data/finintel-demo"
CACHE = ROOT / "exports/align-v2"
BUSY_SQL = """
WITH busy AS (
 SELECT account_id FROM live_sessions WHERE state IN ('ACTIVE','SUSPECT_END','FINALIZING')
 UNION SELECT account_id FROM monitor_cursors WHERE kind='live'
 AND (state IN ('LIVE','UNKNOWN') OR cursor_data->>'last_known'='LIVE')
 UNION SELECT s.account_id FROM recording_runs r LEFT JOIN live_sessions s ON s.id=r.session_id
 WHERE r.ended_at IS NULL
 UNION SELECT account_id FROM recording_leases WHERE expires_at>clock_timestamp()
)
"""
GATE = (
    BUSY_SQL
    + """
SELECT count(*) FROM busy b LEFT JOIN platform_accounts a ON b.account_id=a.id
LEFT JOIN creators c ON c.id=a.creator_id
WHERE (c.name='申明辉' AND ((a.platform='bilibili' AND a.room_id='8877477')
 OR (a.platform='douyin' AND a.web_rid='15600057606'))) IS NOT TRUE
"""
)
SOURCE = """
SELECT json_build_object('id',t.id,'content',t.content_id,'start',t.start_ms,'end',t.end_ms,
 'path',b.relative_path,'sha',b.sha256,'raw',r.current_version_id,
 'corrected',d.current_version_id,'text',coalesce(vc.body,vr.body),'seq',t.sequence_no)
FROM transcript_segments t JOIN documents r ON r.id=t.raw_document_id
JOIN document_versions vr ON vr.id=r.current_version_id
LEFT JOIN documents d ON d.id=t.corrected_document_id
LEFT JOIN document_versions vc ON vc.id=d.current_version_id
JOIN media_artifacts a ON a.id=t.artifact_id AND a.content_id=t.content_id
JOIN media_blobs b ON b.id=a.blob_id
JOIN live_sessions l ON l.content_id=t.content_id
JOIN platform_accounts p ON p.id=l.account_id JOIN creators c ON c.id=p.creator_id
WHERE l.id='{session}' AND c.name='申明辉' AND p.platform='bilibili'
AND p.room_id='8877477' AND l.room_id=p.room_id AND p.live_enabled AND c.active
AND l.creator_id=c.id AND p.archived_at IS NULL AND c.archived_at IS NULL
AND a.released_at IS NULL AND b.deleted_at IS NULL
ORDER BY t.part_no,t.sequence_no
"""


def query(sql: str) -> list[str]:
    return subprocess.check_output(
        [
            "docker",
            "exec",
            "finintel-demo-db-1",
            "psql",
            "-XAtq",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "postgres",
            "-d",
            "finintel",
            "-c",
            "BEGIN READ ONLY;SET LOCAL statement_timeout='4s';SET LOCAL search_path=finintel,public;"
            + sql
            + ";COMMIT",
        ],
        text=True,
        timeout=10,
    ).splitlines()


def identity(row: dict[str, Any]) -> str:
    key = [
        row[k] for k in ("content", "id", "raw", "corrected", "start", "end", "text")
    ]
    return hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()


def verified_audio(row: dict[str, Any]) -> tuple[bytes, bytes]:
    root = (ROOT / "media/audio").resolve()
    path = (ROOT / "media" / row["path"]).resolve()
    if not path.is_relative_to(root) or path.stat().st_size > 2_000_000:
        raise ValueError("音频路径或大小异常")
    blob = path.read_bytes()
    if hashlib.sha256(blob).hexdigest() != row["sha"]:
        raise ValueError("音频校验失败")
    with wave.open(io.BytesIO(blob)) as f:
        if (f.getnchannels(), f.getframerate(), f.getsampwidth()) != (1, 16000, 2):
            raise ValueError("不支持的音频格式")
        data = f.readframes(f.getnframes())
    if abs(len(data) / 32 - (row["end"] - row["start"])) > 3:
        raise ValueError("音频时长异常")
    return blob, data


def pcm(row: dict[str, Any]) -> bytes:
    return verified_audio(row)[1]


class LocalWhisper:
    def __init__(self) -> None:
        os.environ["HF_HUB_OFFLINE"] = "1"
        import mlx.core as mx
        from mlx_whisper.load_models import load_model
        from mlx_whisper.tokenizer import get_tokenizer

        model_dir = (
            Path.home()
            / ".cache/huggingface/hub/models--mlx-community--whisper-large-v3-turbo/snapshots"
            / MODEL_REV
        )
        if not (model_dir / "weights.safetensors").is_file():
            raise FileNotFoundError("未缓存指定对齐模型")
        self.model = load_model(str(model_dir), mx.float16)
        self.tok = get_tokenizer(
            True,
            num_languages=self.model.num_languages,
            language="zh",
            task="transcribe",
        )

    def align(self, row: dict[str, Any]) -> list[list[int]]:
        import mlx.core as mx
        import numpy as np
        from mlx_whisper.audio import log_mel_spectrogram, pad_or_trim
        from mlx_whisper.timing import find_alignment
        from scipy.signal import resample_poly

        x = np.frombuffer(pcm(row), dtype="<i2").astype(np.float32) / 32768
        tokens = self.tok.encode(row["text"])
        if not tokens or len(tokens) > 430 or not 3200 <= len(x) <= 640000:
            return []
        # 只缩放采样时钟，DTW 帧坐标按实际重采样倍率还原。
        scale = max(10, int(np.ceil(len(x) / 48000)))
        samples = resample_poly(x, 10, scale) if scale > 10 else x
        mel = log_mel_spectrogram(pad_or_trim(mx.array(samples)), n_mels=128).astype(
            mx.float16
        )
        words = find_alignment(self.model, self.tok, tokens, mel, len(samples) // 160)
        if "".join(w.word for w in words) != row["text"]:
            return []
        energy = np.sqrt(
            np.mean(x[: len(x) // 320 * 320].reshape(-1, 320) ** 2, axis=1)
        )
        noise, peak = np.percentile(energy, [10, 95])
        if peak < 0.001 or peak < noise * 1.6:
            return []
        spans = []
        index = 0
        for w in words:
            start = index
            index += len(w.word)
            if not any(ch.isalnum() for ch in w.word):
                continue
            a = round(float(w.start) * scale * 100)
            b = min(round(float(w.end) * scale * 100), row["end"] - row["start"])
            if b - a < 40:
                continue
            # DTW 首词常吞并前置静音，在该词的范围寻找持续发声的上升沿。
            if b - a > 500:
                band = energy[a // 20 : b // 20]
                threshold = max(noise * 2, np.percentile(band, 96) * 0.32, 0.0008)
                mask = (
                    np.convolve((band > threshold).astype(int), np.ones(5), mode="same")
                    >= 3
                )
                active = np.flatnonzero(mask)
                if not len(active):
                    continue
                gaps = np.flatnonzero(np.diff(active) > 6)
                onset = active[gaps[-1] + 1] if len(gaps) else active[0]
                a = max(a, int((a // 20 + onset - 2) * 20))
            if b - a >= 40 and b - a <= 2400 and np.isfinite(w.probability):
                spans.append([start, index, row["start"] + a, row["start"] + b])
        return spans


def write_cache(row: dict[str, Any], key: str, spans: list[list[int]]) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=CACHE, delete=False) as tmp:
        json.dump({"key": key, "revision": MODEL_REV, "words": spans}, tmp)
        os.fchmod(tmp.fileno(), 0o644)
    os.replace(tmp.name, CACHE / (key + ".json"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=UUID, nargs="?")
    parser.add_argument(
        "--next",
        action="store_true",
        help="只跟踪本次启动后申明辉 B 站下一场，须设置时限",
    )
    parser.add_argument(
        "--watch-minutes", type=int, default=0, choices=range(241), metavar="0..240"
    )
    args = parser.parse_args()
    if (args.session is None) != args.next or (args.next and not args.watch_minutes):
        parser.error("请指定场次 UUID，或用 --next 和 --watch-minutes 等待下一场")
    deadline = time.monotonic() + args.watch_minutes * 60
    adapter = None
    session = args.session
    since = time.time()
    if args.next:
        print("等待下一场", flush=True)
    while True:
        if session is None:
            if time.monotonic() >= deadline:
                return
            ids = query(f"""
                SELECT l.id FROM live_sessions l JOIN platform_accounts p ON p.id=l.account_id
                JOIN creators c ON c.id=p.creator_id AND l.creator_id=c.id
                WHERE l.detected_at>=to_timestamp({since}) AND c.name='申明辉' AND p.platform='bilibili'
                AND p.room_id='8877477' AND l.room_id=p.room_id AND p.live_enabled AND c.active
                ORDER BY l.detected_at LIMIT 1""")
            if not ids:
                time.sleep(12)
                continue
            session = UUID(ids[0])
            print("已锁定单场", session, flush=True)
        if query(GATE) != ["0"]:
            print("受保护录制，退出", flush=True)
            return
        for record in query(SOURCE.format(session=session)):
            row = json.loads(record)
            key = identity(row)
            if (CACHE / (key + ".json")).exists():
                continue
            if query(GATE) != ["0"]:
                print("受保护录制，退出", flush=True)
                return
            adapter = adapter or LocalWhisper()
            spans = adapter.align(row)
            write_cache(row, key, spans)
            print(row["seq"], len(spans), flush=True)
        if time.monotonic() >= deadline:
            return
        if query(
            f"select id from live_sessions where id='{session}' and state in ('CLOSED','INTERRUPTED') and ended_at<clock_timestamp()-interval '10 minutes'"
        ):
            return
        time.sleep(10)


if __name__ == "__main__":
    main()
