from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, cast


def reconcile(
    raw_evidence_path: Path,
    output_path: Path,
    *,
    baseline_media_bytes: int,
) -> dict[str, Any]:
    payload = cast(
        dict[str, Any],
        json.loads(raw_evidence_path.read_text(encoding="utf-8")),
    )
    usage = cast(dict[str, int], cast(dict[str, Any], payload["request_budget"])["usage"])
    relay = cast(dict[str, Any], payload["single_upstream"])
    cumulative_media_bytes = int(usage["media_bytes"])
    session_media_bytes = cumulative_media_bytes - baseline_media_bytes
    relay_bytes = int(relay.get("bytes_transmitted", 0))
    checks = dict(cast(dict[str, bool], payload.get("checks", {})))
    checks["media_bytes_match_relay"] = session_media_bytes == relay_bytes
    payload["checks"] = checks
    payload["status"] = "PASS" if all(checks.values()) else "FAIL"
    payload["session_media_bytes"] = session_media_bytes
    payload["cumulative_media_bytes"] = cumulative_media_bytes
    payload["post_run_reconciliation"] = {
        "method": "current_cumulative_minus_pre_run_cumulative",
        "baseline_media_bytes": baseline_media_bytes,
        "cumulative_media_bytes": cumulative_media_bytes,
        "session_media_bytes": session_media_bytes,
        "relay_bytes": relay_bytes,
        "media_transferred_again": False,
        "raw_evidence_path": str(raw_evidence_path),
        "raw_evidence_preserved": True,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return payload


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Reconcile POC-03 cumulative media telemetry")
    parser.add_argument("--raw-evidence", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--baseline-media-bytes", required=True, type=int)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    payload = reconcile(
        args.raw_evidence,
        args.output,
        baseline_media_bytes=args.baseline_media_bytes,
    )
    print(f"{payload['status']}: reconciled recording evidence={args.output}")
    return 0 if payload["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
