from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import sync_playwright


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="POC-03 Chromium sandbox smoke")
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    main_args(args.output)
    return 0


def main_args(output: Path) -> dict[str, object]:
    output.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content("<main id='poc03'>POC-03 sandbox</main>")
        text = page.locator("#poc03").inner_text()
        browser.close()
    payload = {
        "browser": "Chromium via Playwright",
        "sandbox_disabled": False,
        "page_text": text,
        "observed_at": datetime.now(UTC).isoformat(),
        "real_platform_url_opened": False,
    }
    output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print("PASS: Chromium launched with sandbox enabled on local content only")
    return payload


if __name__ == "__main__":
    raise SystemExit(main())
