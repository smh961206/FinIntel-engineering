"""从标准输入读取查询词，只读回溯合成场次的部分报告。"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from finintel.db.session import Database, DatabaseSettings
from finintel.timeline.report_trace import TracePage, trace_report


async def _read(session_id: UUID, query: str, limit: int) -> TracePage:
    directory = os.environ.get("FININTEL_MEDIA_DIR")
    root = Path(directory) if directory else None
    if root and (not root.is_absolute() or ".." in root.parts):
        raise ValueError("媒体根目录无效")
    database = Database(DatabaseSettings.from_environment())
    try:
        return await trace_report(database, session_id, query, limit=limit, root=root)
    finally:
        await database.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="从标准输入读取一行查询词，返回合成场次的分片引用。"
    )
    parser.add_argument("session_id", type=UUID, help="合成场次 UUID")
    parser.add_argument("--limit", type=int, default=10, help="最多返回 1 到 50 条引用")
    args = parser.parse_args()
    try:
        if not 1 <= args.limit <= 50:
            raise ValueError
        query = sys.stdin.readline(66).rstrip("\n")
        if not query.strip() or len(query) > 64:
            raise ValueError
        page = asyncio.run(_read(args.session_id, query, args.limit))
    except (ValueError, RuntimeError, OSError, SQLAlchemyError) as exc:
        print(
            json.dumps(
                {
                    "error": type(exc).__name__,
                    "message": "请检查查询词、场次、报告索引和本地配置。",
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2
    print(page.model_dump_json())
    return 0 if page.items else 1


if __name__ == "__main__":
    raise SystemExit(main())
