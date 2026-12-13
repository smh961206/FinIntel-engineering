from __future__ import annotations

import argparse
import json
import os
import signal
import threading
from pathlib import Path

from .http_source import start_http_server
from .models import utc_now
from .source_farm import SourceFarm


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FinIntel POC-01 synthetic source container")
    parser.add_argument("--health", action="store_true")
    return parser.parse_args()


def _root() -> Path:
    return Path(os.environ.get("POC01_SOURCE_ROOT", "/source-data"))


def health() -> int:
    root = _root()
    ready_path = root / "ready.json"
    if not ready_path.exists():
        return 1
    ready = json.loads(ready_path.read_text(encoding="utf-8"))
    base_url = str(ready["base_url"])
    playlist = root / "data" / "sources" / "ch01" / "index.m3u8"
    if not playlist.exists() or playlist.read_text(encoding="utf-8").count("#EXTINF") < 2:
        return 1
    if base_url.rstrip("/") != "http://0.0.0.0:8080":
        return 1
    return 0


def main() -> int:
    args = parse_args()
    if args.health:
        return health()
    root = _root()
    port = int(os.environ.get("POC01_SOURCE_PORT", "8080"))
    duration_s = int(os.environ.get("POC01_SOURCE_DURATION_SECONDS", "900"))
    base_url = f"http://0.0.0.0:{port}"
    server, _thread = start_http_server(root, host="0.0.0.0", port=port)
    farm = SourceFarm(
        root / "data" / "sources",
        base_url,
        source_duration_s=duration_s,
    )
    stopped = threading.Event()

    def stop(_signum: int, _frame: object) -> None:
        stopped.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        farm.start()
        ready = {
            "status": "ready",
            "ready_at": utc_now(),
            "base_url": base_url,
            "duration_s": duration_s,
            "channels": ["ch01", "ch02", "ch03", "ch04", "ch05"],
        }
        ready_path = root / "ready.json"
        temporary = ready_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(ready, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, ready_path)
        while not stopped.wait(0.5):
            pass
    finally:
        farm.stop()
        server.shutdown()
        server.server_close()
        (root / "ready.json").unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
