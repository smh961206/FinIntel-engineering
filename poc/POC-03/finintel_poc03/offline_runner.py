from __future__ import annotations

import argparse
import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .adapters import adapter_for
from .capabilities import load_matrix, matrix_summary, write_platform_matrices
from .errors import classify_http_error
from .fixtures import FakePlatformTransport
from .links import parse_platform_link
from .models import MatrixStatus, Platform


def _matrix_markdown(platform: Platform, output: Path) -> Path:
    data = json.loads((output / f"{platform.value}.capability-matrix.json").read_text())
    lines = [
        f"# {platform.value} 能力矩阵",
        "",
        f"- 环境：{data['environment']}",
        "- 真实授权：未提供；所有真实能力保持 BLOCKED/NOT_TESTED。",
        "",
        "| 能力 | 状态 | 证据范围 | 限制 |",
        "|---|---|---|---|",
    ]
    for row in data["rows"]:
        limitations = "；".join(item.rstrip("。") for item in row["limitations"]) + "。"
        lines.append(f"| {row['capability']} | {row['status']} | {row['scope']} | {limitations} |")
    path = output / f"{platform.value}.capability-matrix.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


async def _contract_probe(platform: Platform) -> dict[str, Any]:
    transport = FakePlatformTransport(platform)
    adapter = adapter_for(platform, transport)
    started = time.perf_counter()
    auth = await adapter.check_auth()
    creator_url = (
        "https://space.bilibili.com/10001"
        if platform == Platform.BILIBILI
        else "https://www.douyin.com/user/sec-10001"
    )
    creator = await adapter.resolve_creator(creator_url)
    live = await adapter.get_live_status(
        creator.platform_creator_id,
        room_id=creator.room_id,
        web_rid=creator.web_rid,
    )
    live_media = await adapter.resolve_live_media(
        room_id=creator.room_id,
        web_rid=creator.web_rid,
    )
    page = await adapter.list_publications(creator.platform_creator_id)
    detail = await adapter.get_publication(page.items[-1].publication_id)
    media = await adapter.resolve_publication_media(detail)
    elapsed_ms = (time.perf_counter() - started) * 1000
    return {
        "platform": platform.value,
        "fixture_contract": MatrixStatus.PASS.value,
        "platform_version": "FAKE_FIXTURE_V1",
        "operation_count": len(transport.calls),
        "elapsed_ms": elapsed_ms,
        "auth_state": auth.state.value,
        "identity_field_present": bool(creator.platform_creator_id),
        "live_state": live.state.value,
        "publication_count": len(page.items),
        "detail_kind": detail.summary.kind.value,
        "video_parts": len(detail.video_parts),
        "live_media_secret_redacted": "secret-ref" not in repr(live_media),
        "publication_media_count": len(media),
        "limitations": "Fake transport only; not real platform evidence",
    }


def run(output: Path) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    contracts = {platform.value: asyncio.run(_contract_probe(platform)) for platform in Platform}
    matrix_paths = write_platform_matrices(output)
    markdown_paths = {platform.value: _matrix_markdown(platform, output) for platform in Platform}
    summaries = {
        platform.value: matrix_summary(load_matrix(matrix_paths[platform.value]))
        for platform in Platform
    }
    error_cases = [
        classify_http_error(401).to_public_dict(),
        classify_http_error(403).to_public_dict(),
        classify_http_error(429, retry_after_s=7).to_public_dict(),
        classify_http_error(503).to_public_dict(),
    ]
    link_cases = {
        "bilibili_video": parse_platform_link(
            Platform.BILIBILI,
            "https://www.bilibili.com/video/BV1POC03FIXTURE",
        ).model_dump(mode="json"),
        "bilibili_short": parse_platform_link(
            Platform.BILIBILI,
            "https://b23.tv/poc03",
        ).model_dump(mode="json"),
        "douyin_image_text": parse_platform_link(
            Platform.DOUYIN,
            "https://www.douyin.com/note/30001",
        ).model_dump(mode="json"),
    }
    payload = {
        "generated_at": datetime.now(UTC).isoformat(),
        "authorization": {
            "real_platform_access": False,
            "real_credentials_used": False,
            "paid_ai_calls": False,
            "reason": "Stage B requires explicit account/content/request-limit authorization",
        },
        "fixture_contracts": contracts,
        "capability_matrix_summary": summaries,
        "error_classification_examples": error_cases,
        "link_parse_examples": link_cases,
        "real_capability_status": "BLOCKED_PENDING_EXPLICIT_AUTHORIZATION",
    }
    (output / "offline-contract-results.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    payload["generated_markdown"] = {key: str(value) for key, value in markdown_paths.items()}
    return payload


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="POC-03 offline contract runner")
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    payload = run(args.output)
    print(json.dumps(payload["capability_matrix_summary"], ensure_ascii=False, sort_keys=True))
    print("PASS: offline fake contracts; real platform capabilities remain blocked")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
