from __future__ import annotations

import argparse
import signal
import threading
from pathlib import Path

from .state import StateStore
from .supervisor import ChannelSupervisor


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="POC-01 supervisor crash/restart worker")
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--channel-id", required=True)
    parser.add_argument("--source-url", required=True)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--disable-audio", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    store = StateStore(args.db)
    store.initialize()
    store.get_session(args.session_id)
    supervisor = ChannelSupervisor(
        store=store,
        session_id=args.session_id,
        channel_id=args.channel_id,
        source_url=args.source_url,
        output_root=args.output_root,
        enable_audio=not args.disable_audio,
    )
    stopped = threading.Event()

    def request_stop(_signum: int, _frame: object) -> None:
        stopped.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    supervisor.start()
    while not stopped.wait(0.5):
        pass
    supervisor.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
