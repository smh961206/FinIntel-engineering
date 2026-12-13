from __future__ import annotations

import asyncio
import os

from procrastinate import App, PsycopgConnector


async def main() -> None:
    app = App(
        connector=PsycopgConnector(
            conninfo=os.environ["POC02_MIGRATE_DSN"],
        )
    )
    async with app.open_async():
        await app.schema_manager.apply_schema_async()
    print("POC-02: Procrastinate 3.12.0 schema applied")


if __name__ == "__main__":
    asyncio.run(main())
