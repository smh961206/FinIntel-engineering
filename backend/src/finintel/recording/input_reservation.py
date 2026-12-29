"""旧运行只预约下一次采集起点。任何预约都不得登记为录像或 PTS 缺口。"""

import re
from typing import Any

from .input_journal import InputEvidence, input_name
from .live_hls import published_tail

INPUT_KIND = "INPUT_V1"


def _digest(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value))


def input_boundary(info: dict[str, Any]) -> dict[str, Any]:
    """仅由本代已持久化的关闭证据计算，首次提交、接续和后台核验共用。"""
    proof = InputEvidence.from_metadata(info.get("input_capture"))
    timing = info.get("input_timing")
    start = info.get("start_ms")
    if (
        info.get("media_started") is not True
        or proof.name != input_name(proof.media_format)
        or proof.metadata() != info["input_capture"]
        or not _digest(proof.digest)
        or not _digest(proof.manifest_digest)
        or type(start) is not int
        or start < 0
        or not isinstance(timing, dict)
        or timing.keys() != {"media_count", "receipt_ms", "idle_ms"}
        or any(type(v) is not int or v < 0 for v in timing.values())
        or not timing["media_count"]
    ):
        raise ValueError("原件预约缺少关闭或收件证据")

    published = info.get("last_end_ms", start)
    if type(published) is not int or published < start:
        raise ValueError("原件预约的滚动前缀不符")
    tail = published_tail(info.get("hls_tail", []), published, start)
    if tail is None and proof.media_format == "flv":
        # 闭合片可能跨越时间戳前跳。仅在独立的原件收件和媒体时钟均能
        # 佐证时接受长片，不能用待检尾片自身放大预约上界。
        elapsed = info.get("input_elapsed_ms")
        if (
            type(elapsed) is int
            and 0 < elapsed <= max(timing["receipt_ms"], published - start) + 120_000
        ):
            candidate = published_tail(info.get("hls_tail"), published, start, max_part_ms=elapsed)
            if candidate and candidate[-1][1] <= start + elapsed:
                tail = candidate
    if tail is None:
        raise ValueError("原件预约的直播尾片不符")
    if tail:
        published = tail[-1][1]

    receipt = timing["receipt_ms"]
    if proof.media_format == "flv":
        span = info.get("input_elapsed_ms")
        # 原始时间戳跳变不能把后续运行推到远期。允许初次缓存和短时追赶。
        if (
            type(span) is not int
            or not 0 < span <= max(receipt, published - start) + 120_000
            or timing["media_count"] < 2
        ):
            raise ValueError("原件预约缺少可信 FLV 跨度")
    else:
        hls = info.get("hls_boundary")
        if not isinstance(hls, dict) or hls.get("format") != proof.media_format:
            raise ValueError("原件预约缺少 HLS 边界")
        first, after = hls.get("first_sequence"), hls.get("next_sequence")
        if (
            type(first) is not int
            or type(after) is not int
            or first < 0
            or after - first != timing["media_count"]
        ):
            raise ValueError("原件预约 HLS 序号与收件数不符")
        span = hls.get("media_duration_ms")
        if span is None and published > start:
            # 旧清单没有 EXTINF，至少需要已发布片段和收件跨度共同作证。
            span = published - start
        if type(span) is not int or not 0 < span <= 60_000 * timing["media_count"]:
            raise ValueError("原件预约缺少可信 HLS 跨度")

    # 最后一份媒体之后等待重连的时间只计算一次。续录另外只加租约释放后的间隔。
    end = max(published, start + max(span, receipt) + timing["idle_ms"])
    # 新 FLV 停滞时分别保留交付跨度和源时钟。已消费的本地积压不能再
    # 叠加到后继起点。仅在有足够尾帧余量且两种证据相容时使用媒体跨度。
    if (
        proof.media_format == "flv"
        and info.get("flv_boundary_clock") == "media_v2"
        and timing["idle_ms"] >= 1000
        and published - start <= span + 1000
    ):
        end = max(published, start + span) + timing["idle_ms"]
    if end >= 2**63:
        raise ValueError("原件预约时间轴越界")
    return {
        "kind": INPUT_KIND,
        "end_ms": end,
        "published_end_ms": published,
        "source_span_ms": span,
        "timing": timing,
        "input": proof.metadata(),
    }


def valid_reservation(info: dict[str, Any], value: object) -> bool:
    if (
        not isinstance(value, dict)
        or type(value.get("end_ms")) is not int
        or type(info.get("start_ms")) is not int
        or value["end_ms"] <= info["start_ms"]
        or not isinstance(value.get("input"), dict)
        or value["input"] != info.get("input_capture")
    ):
        return False
    if value.get("kind") == INPUT_KIND:
        try:
            return value == input_boundary(info)
        except ValueError:
            return False
    # 旧 CSV 契约仍要求精确终点及真实的清单摘要。
    return value.keys() == {"video_csv_sha256", "input", "end_ms"} and _digest(
        value["video_csv_sha256"]
    )
