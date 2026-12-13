"""One-shot schema and fake-mode recovery preflight."""

from __future__ import annotations

import asyncio
import json

from finintel.config.models import Role
from finintel.app_runtime import (
    CURRENT_MIGRATION_REVISION,
    EXPECTED_BUSINESS_TABLES,
    RuntimeContext,
)


async def recover() -> None:
    context = await RuntimeContext.build(Role.RECOVER)
    try:
        await context.database.ping()
        revision = await context.schema_revision()
        tables = await context.business_table_count()
        if revision != CURRENT_MIGRATION_REVISION:
            raise RuntimeError(f"schema revision mismatch: {revision}")
        if tables != EXPECTED_BUSINESS_TABLES:
            raise RuntimeError(f"business table count mismatch: {tables}")
        if (
            context.settings.runtime.capture_enabled
            or context.settings.runtime.paid_calls_enabled
            or context.settings.runtime.mode != "fake"
        ):
            raise RuntimeError("unsafe runtime mode")
        print(
            json.dumps(
                {
                    "status": "ready",
                    "schema": revision,
                    "tables": tables,
                    "mode": "fake",
                    "business_runtime": "not_implemented",
                },
                sort_keys=True,
            )
        )
    finally:
        await context.close()


def main() -> None:
    asyncio.run(recover())


if __name__ == "__main__":
    main()
