"""仅供明确指定的已关场 B 站录制使用。默认检查，--apply 才写入。"""

import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path
from uuid import UUID


def inventory(folder: Path) -> list[dict[str, str]]:
    """在保留副本的主机上核对独立 MP4 摘要，不接受清单提供的任意路径。"""
    if not folder.is_dir() or folder.is_symlink():
        raise ValueError("副本目录不可用")
    results = []
    for i, meta in enumerate(sorted(folder.glob("[0-9][0-9][0-9][0-9].json")), 1):
        if meta.is_symlink() or meta.name != f"{i:04d}.json" or meta.stat().st_size > 4096:
            raise ValueError("独立清单片序异常")
        item = json.loads(meta.read_bytes())
        clip = folder / f"{i:04d}.mp4"
        if (
            clip.is_symlink()
            or not clip.is_file()
            or clip.name != item["file"]
            or clip.stat().st_size != item["size"]
            or item["source"] != f"video-{i - 1:06d}.mkv"
        ):
            raise ValueError("独立副本位置或大小异常")
        with clip.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != item["mp4_sha256"]:
                raise ValueError("独立副本摘要不符")
        results.append(
            dict(name=item["source"], start=item["start"], end=item["end"], sha256=item["sha256"])
        )
    if not results:
        raise ValueError("未找到独立清单")
    return results


async def run(sid: UUID, apply: bool) -> None:
    from finintel.app_runtime import _database
    from finintel.config.loader import load_effective_settings
    from finintel.config.models import Role
    from finintel.recording.backfill import Evidence, backfill
    from finintel.secret_store.runtime import normalize_runtime_secrets

    raw = json.load(sys.stdin)
    if UUID(raw["session"]) != sid:
        raise ValueError("清单不属于指定场次")
    copies = {UUID(k): [Evidence(**row) for row in rows] for k, rows in raw["runs"].items()}
    settings = normalize_runtime_secrets(load_effective_settings(role=Role.COLLECTOR))
    db = _database(settings)
    try:
        count = await backfill(db, settings.deployment.media_dir, sid, copies, apply=apply)
        print("已补登" if apply else "可核验补登", count, "片")
    finally:
        await db.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=UUID)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--inventory", nargs=2, action="append", metavar=("RUN", "DIR"))
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.inventory:
        runs = {str(UUID(key)): inventory(Path(folder)) for key, folder in args.inventory}
        if len(runs) != len(args.inventory):
            raise ValueError("指定了重复运行")
        print(json.dumps({"session": str(args.session), "runs": runs}))
    else:
        asyncio.run(run(args.session, args.apply))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("补登记核验失败", type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
