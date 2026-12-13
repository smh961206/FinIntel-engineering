from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from .http_source import start_http_server
from .playback import write_browser_page


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Serve a POC-01 playback page for external Chrome")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--timeout", type=float, default=90)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output = args.output.resolve()
    server, _thread = start_http_server(output)
    try:
        _page_path, page_url = write_browser_page(server, output)
        evidence_dir = output / "evidence"
        evidence_dir.mkdir(parents=True, exist_ok=True)
        screenshot_path = evidence_dir / "chromium-seek.png"
        screenshot_path.unlink(missing_ok=True)
        profile_path = output / "data" / "browser-profile-stage"
        request = {
            "page_url": page_url,
            "screenshot_path": str(screenshot_path),
            "profile_path": str(profile_path),
        }
        request_path = output / "raw" / "browser-request.json"
        request_path.write_text(
            json.dumps(request, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(json.dumps(request, ensure_ascii=False), flush=True)
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            results = server.state.browser_results_snapshot()
            if any(result.get("status") in {"ready", "error"} for result in results):
                break
            time.sleep(0.25)
        results = server.state.browser_results_snapshot()
        results_path = evidence_dir / "chromium-results.json"
        results_path.write_text(
            json.dumps(results, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        ready = any(result.get("status") == "ready" for result in results)
        return 0 if ready and screenshot_path.exists() else 1
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
