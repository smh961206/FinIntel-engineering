from __future__ import annotations

import socket
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def iso_from_epoch(value: float) -> str:
    return datetime.fromtimestamp(value, UTC).isoformat(timespec="milliseconds")


def runtime_epoch() -> str:
    """Identify this host or container PID namespace.

    Linux containers receive a distinct PID namespace inode, so a PID recorded
    before a container restart must never be signalled from the new namespace.
    """

    hostname = socket.gethostname()
    proc_pid_namespace = Path("/proc/self/ns/pid")
    proc_boot_id = Path("/proc/sys/kernel/random/boot_id")
    if proc_pid_namespace.exists() and proc_boot_id.exists():
        namespace_inode = proc_pid_namespace.stat().st_ino
        boot_id = proc_boot_id.read_text(encoding="utf-8").strip()
        pid1_start_ticks = "unknown"
        try:
            stat_fields = Path("/proc/1/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
            pid1_start_ticks = stat_fields[19]
        except (FileNotFoundError, IndexError):
            pass
        return f"pidns:{hostname}:{boot_id}:{namespace_inode}:{pid1_start_ticks}"
    return f"host:{hostname}"


@dataclass(frozen=True)
class ChannelSpec:
    channel_id: str
    border_hex: str
    frequency_hz: int

    @property
    def border_color(self) -> str:
        return f"0x{self.border_hex}"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


CHANNELS: tuple[ChannelSpec, ...] = (
    ChannelSpec("ch01", "e6194b", 440),
    ChannelSpec("ch02", "3cb44b", 554),
    ChannelSpec("ch03", "4363d8", 659),
    ChannelSpec("ch04", "f58231", 784),
    ChannelSpec("ch05", "911eb4", 880),
)


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    pgid: int
    started_epoch: float
    marker: str
    runtime_epoch: str = "host"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SegmentRow:
    path: str
    relative_start_s: float
    relative_end_s: float
    absolute_start_s: float
    duration_s: float
    size_bytes: int
    sha256: str
    status: str
    keyframe_start: bool | None = None
    sample_count: int | None = None
    sample_rate: int | None = None
    channels: int | None = None
    detail_path: str | None = None


def percentile(values: list[float], quantile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    index = (len(ordered) - 1) * quantile
    lower = int(index)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = index - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction
