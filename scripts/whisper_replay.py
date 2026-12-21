"""M1-03 宿主机离线对照。只读已授权音频，不向业务数据库回写结果。"""

from __future__ import annotations

import argparse
import json
import os
import resource
import time
from pathlib import Path
from uuid import UUID

import live_align as source


def check_idle() -> None:
    busy = source.query(
        source.BUSY_SQL
        + """
    SELECT c.name,a.platform FROM busy b LEFT JOIN platform_accounts a ON b.account_id=a.id
    LEFT JOIN creators c ON c.id=a.creator_id"""
    )
    if busy:
        raise SystemExit(f"有在途直播、监控或录制，停止回放 {busy}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=UUID)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--burst", action="store_true")
    mode.add_argument(
        "--retry", nargs="+", type=int, help="按分片序号去掉提示并增强音量"
    )
    parser.add_argument("--split", action="store_true", help="复测时在中段低能量处拆分")
    args = parser.parse_args()
    if args.split and not args.retry:
        parser.error("拆分复测需要 --retry")
    os.umask(0o077)
    os.environ["HF_HUB_OFFLINE"] = "1"
    check_idle()
    sql = source.SOURCE.replace("'text',coalesce(vc.body,vr.body),", "")
    rows = [json.loads(s) for s in source.query(sql.format(session=args.session))]
    if not rows or len({row["sha"] for row in rows}) != len(rows):
        raise SystemExit("无可验证的唯一输入")
    path = source.ROOT.parent / "recovery" / ("whisper-" + str(args.session))
    path.mkdir(parents=True, exist_ok=True)
    model = (
        Path.home()
        / ".cache/huggingface/hub/models--mlx-community--whisper-large-v3-turbo/snapshots"
        / source.MODEL_REV
    )
    if not (model / "weights.safetensors").is_file():
        raise SystemExit("模型缺失")
    import mlx.core as mx
    import mlx_whisper
    import numpy as np

    runs = [("1", rows)]
    if args.burst:
        if len(rows) < 8:
            raise SystemExit("回放至少需要 8 片")
        runs = [(str(size), rows[:size]) for size in (2, 4, 6, 8)]
    if args.retry:
        from finintel.transcription.quality import enhance_pcm16

        selected = [row for row in rows if row["seq"] in args.retry]
        if len(selected) != len(set(args.retry)):
            raise SystemExit("复测分片不存在或序号不唯一")
        runs = [("split" if args.split else "0", selected)]
    for size, batch in runs:
        if args.burst:
            done = sum(
                (path / f"{size}-{row['seq']:03d}.json").exists() for row in batch
            )
            if 0 < done < len(batch):
                raise SystemExit("突发测试中断，不能累加不同批次的排队耗时")
        clock = time.monotonic()
        for i, row in enumerate(batch):
            dest = path / f"{size}-{row['seq']:03d}.json"
            if dest.exists():
                cached = json.loads(dest.read_text())
                if cached["model"] != source.MODEL_REV or any(
                    cached[k] != row[k] for k in ("sha", "seq", "start", "end")
                ):
                    raise SystemExit("历史输入不一致")
                continue
            check_idle()
            started = time.monotonic()
            cpu = time.process_time()
            original, pcm = source.verified_audio(row)
            gain = 0.0
            if args.retry:
                wav, measured = enhance_pcm16(original)
                if len(wav) != len(pcm) + 44 or measured.gain_db < 0:
                    raise ValueError("非标准音频")
                pcm = wav[44:]
                gain = measured.gain_db
            samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
            windows = [(0, len(samples))]
            if args.split:
                mid = len(samples) // 2
                radius = min(48000, mid // 3)
                pivot = min(
                    range(mid - radius, mid + radius, 320),
                    key=lambda j: float(np.mean(samples[j - 1200 : j + 1200] ** 2)),
                )
                windows = [(0, pivot), (pivot, len(samples))]
            texts = []
            words = []
            for left, right in windows:
                if left:
                    check_idle()
                result = mlx_whisper.transcribe(
                    samples[left:right],
                    path_or_hf_repo=str(model),
                    language="zh",
                    task="transcribe",
                    temperature=0.0,
                    condition_on_previous_text=False,
                    word_timestamps=True,
                    initial_prompt=None
                    if args.retry
                    else "以下是普通话直播的简体中文逐字稿。",
                    verbose=None,
                )
                texts.append(result["text"])
                for seg in result["segments"]:
                    for w in seg.get("words", []):
                        words.append(
                            {
                                **w,
                                "start": w["start"] + left / 16000,
                                "end": w["end"] + left / 16000,
                            }
                        )
            elapsed = time.monotonic() - started
            stats = {
                "seq": row["seq"],
                "gain_db": gain,
                "sha": row["sha"],
                "model": source.MODEL_REV,
                "start": row["start"],
                "end": row["end"],
                "seconds": elapsed,
                "queue_elapsed": time.monotonic() - clock,
                "cpu": time.process_time() - cpu,
                "rss": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                "mlx_peak": mx.get_peak_memory(),
                "text": "".join(texts),
                "words": words,
            }
            tmp = dest.with_suffix(".partial")
            tmp.write_text(json.dumps(stats, ensure_ascii=False, default=float))
            tmp.replace(dest)
            print(
                size,
                i,
                len(result["text"]),
                round(elapsed, 2),
                round(stats["queue_elapsed"], 2),
                flush=True,
            )


if __name__ == "__main__":
    main()
