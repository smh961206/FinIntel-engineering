"""本机合成录制尾片的只读诊断命令。"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from finintel.db.session import Database, DatabaseSettings
from finintel.recording.diagnostics import TailDiagnostics, diagnose_tail


async def _inspect(run_id: UUID, *, decode: bool, seek_ms: int | None) -> TailDiagnostics:
    root = Path(os.environ.get("FININTEL_MEDIA_DIR", "/data/media"))
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("媒体根目录无效")
    database = Database(DatabaseSettings.from_environment())
    try:
        return await diagnose_tail(database, root, run_id, decode=decode, seek_ms=seek_ms)
    finally:
        await database.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="只读核对合成录像，输出 JSON，不执行补登。")
    parser.add_argument("run_id", type=UUID, help="录制运行 UUID")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--seek-ms", type=int, help="按各 MKV 首帧起算，抽检指定毫秒偏移或之后的视频帧"
    )
    mode.add_argument("--decode", action="store_true", help="对摘要匹配的合成录像执行本地解码检查")
    args = parser.parse_args()
    if args.seek_ms is not None and not 0 <= args.seek_ms <= 2**31 - 1:
        parser.error("偏移必须介于 0 和 2147483647 毫秒之间")
    try:
        report = asyncio.run(_inspect(args.run_id, decode=args.decode, seek_ms=args.seek_ms))
    except (ValueError, RuntimeError, OSError, SQLAlchemyError) as exc:
        # 不回显数据库地址、参数、媒体路径或原始异常。
        print(
            json.dumps(
                {"error": type(exc).__name__, "message": "请检查本地配置和合成录制编号。"},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2
    print(
        json.dumps(
            {
                **report.model_dump(mode="json"),
                "needs_review": report.needs_review,
                "review_actions": report.review_actions,
            },
            ensure_ascii=False,
        )
    )
    return 1 if report.needs_review else 0


if __name__ == "__main__":
    raise SystemExit(main())
