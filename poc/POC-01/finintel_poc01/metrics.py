from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .http_source import SourceServerState
from .models import percentile, utc_now


def _directory_size(path: Path) -> int:
    total = 0
    for candidate in path.rglob("*"):
        try:
            if candidate.is_file() and not candidate.is_symlink():
                total += candidate.stat().st_size
        except FileNotFoundError:
            continue
    return total


def _ffmpeg_resources(data_root: Path) -> tuple[int, float, int]:
    result = subprocess.run(
        ["ps", "-axo", "pid=,pcpu=,rss=,command="],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ps resource sample failed: {result.stderr.strip()}")
    root_text = str(data_root)
    count = 0
    cpu_percent = 0.0
    rss_kib = 0
    for line in result.stdout.splitlines():
        parts = line.strip().split(None, 3)
        if len(parts) != 4:
            continue
        _pid, cpu_text, rss_text, command = parts
        if "ffmpeg" not in command or root_text not in command:
            continue
        try:
            cpu_percent += float(cpu_text)
            rss_kib += int(rss_text)
        except ValueError:
            continue
        count += 1
    return count, cpu_percent, rss_kib * 1024


class ResourceSampler:
    def __init__(
        self,
        data_root: Path,
        http_state: SourceServerState,
        output_path: Path,
        interval_s: float = 2.0,
    ) -> None:
        self.data_root = data_root
        self.http_state = http_state
        self.output_path = output_path
        self.interval_s = interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name="poc01-resource-sampler",
            daemon=True,
        )
        self.samples: list[dict[str, Any]] = []
        self._previous_disk: int | None = None
        self._previous_network: int | None = None
        self._previous_time: float | None = None

    def start(self) -> None:
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.output_path.write_text("", encoding="utf-8")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)

    def _run(self) -> None:
        while not self._stop.wait(self.interval_s):
            now = time.monotonic()
            process_count, cpu_percent, rss_bytes = _ffmpeg_resources(self.data_root)
            disk_bytes = _directory_size(self.data_root)
            network = self.http_state.stats()
            network_bytes = network["source_body_bytes"]
            disk_rate = 0.0
            network_rate = 0.0
            if self._previous_time is not None:
                elapsed = max(now - self._previous_time, 0.001)
                if self._previous_disk is not None:
                    disk_rate = max(0, disk_bytes - self._previous_disk) / elapsed
                if self._previous_network is not None:
                    network_rate = max(0, network_bytes - self._previous_network) / elapsed
            load_1m, load_5m, load_15m = os.getloadavg()
            sample = {
                "sampled_at": utc_now(),
                "monotonic_s": now,
                "ffmpeg_process_count": process_count,
                "ffmpeg_cpu_percent_sum": cpu_percent,
                "equivalent_cpu_cores": cpu_percent / 100.0,
                "host_cpu_fraction": cpu_percent / (100.0 * (os.cpu_count() or 1)),
                "ffmpeg_rss_bytes": rss_bytes,
                "data_root_bytes": disk_bytes,
                "disk_write_bytes_per_s": disk_rate,
                "loopback_source_bytes_per_s": network_rate,
                "http_total_requests": network["total_requests"],
                "http_error_responses": network["error_responses"],
                "load_1m": load_1m,
                "load_5m": load_5m,
                "load_15m": load_15m,
            }
            self.samples.append(sample)
            with self.output_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(sample, ensure_ascii=False, sort_keys=True) + "\n")
            self._previous_time = now
            self._previous_disk = disk_bytes
            self._previous_network = network_bytes

    def summary(self) -> dict[str, Any]:
        cpu = [float(sample["ffmpeg_cpu_percent_sum"]) for sample in self.samples]
        rss = [float(sample["ffmpeg_rss_bytes"]) for sample in self.samples]
        disk_rates = [float(sample["disk_write_bytes_per_s"]) for sample in self.samples]
        network_rates = [float(sample["loopback_source_bytes_per_s"]) for sample in self.samples]
        counts = [int(sample["ffmpeg_process_count"]) for sample in self.samples]

        def stats(values: list[float]) -> dict[str, float]:
            if not values:
                return {"avg": 0.0, "p95": 0.0, "max": 0.0}
            return {
                "avg": sum(values) / len(values),
                "p95": percentile(values, 0.95),
                "max": max(values),
            }

        return {
            "sample_count": len(self.samples),
            "sample_interval_s": self.interval_s,
            "ffmpeg_process_count_max": max(counts) if counts else 0,
            "ffmpeg_cpu_percent_sum": stats(cpu),
            "equivalent_cpu_cores": {key: value / 100.0 for key, value in stats(cpu).items()},
            "host_cpu_fraction": {
                key: value / (100.0 * (os.cpu_count() or 1)) for key, value in stats(cpu).items()
            },
            "ffmpeg_rss_bytes": stats(rss),
            "disk_write_bytes_per_s": stats(disk_rates),
            "loopback_source_bytes_per_s": stats(network_rates),
            "http_stats": self.http_state.stats(),
        }
