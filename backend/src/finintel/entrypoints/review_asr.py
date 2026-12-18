"""只读列出本地 Fake ASR 的待核查项。"""

import argparse
import asyncio
import json
import sys
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from finintel.db.session import Database, DatabaseSettings
from finintel.transcription.evidence import Evidence, inspect_asr
from finintel.transcription.review import ReviewPage, review_asr


async def _read(after: UUID | None, limit: int, task_id: UUID | None) -> ReviewPage | Evidence:
    database = Database(DatabaseSettings.from_environment())
    try:
        if task_id:
            return await inspect_asr(database, task_id)
        return await review_asr(database, after=after, limit=limit)
    finally:
        await database.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="只读检查本地 Fake ASR。即使本页无异常，也请检查 next_cursor 是否为空。"
    )
    parser.add_argument("--after", type=UUID, help="上一页返回的 next_cursor")
    parser.add_argument("--limit", type=int, help="本页检查任务数，范围 1 到 100")
    parser.add_argument("--task-id", type=UUID, help="只查看该 Fake ASR 任务的证据")
    args = parser.parse_args()
    if args.task_id and (args.after or args.limit is not None):
        parser.error("单任务核查不能使用分页参数")
    if args.limit is None:
        args.limit = 32
    if not 1 <= args.limit <= 100:
        parser.error("每页须检查 1 到 100 项任务")
    try:
        page = asyncio.run(_read(args.after, args.limit, args.task_id))
    except (ValueError, RuntimeError, OSError, SQLAlchemyError) as exc:
        print(
            json.dumps(
                {"error": type(exc).__name__, "message": "无法读取 ASR 核查清单。"},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2
    print(page.model_dump_json())
    return int(bool(page.issues if isinstance(page, Evidence) else page.items))


if __name__ == "__main__":
    raise SystemExit(main())
