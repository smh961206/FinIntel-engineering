"""Official Procrastinate schema application in the isolated queue schema."""

from __future__ import annotations

import asyncio

import psycopg
from procrastinate import App, PsycopgConnector


async def _apply(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute("CREATE SCHEMA IF NOT EXISTS procrastinate AUTHORIZATION finintel_owner")
        present = connection.execute(
            """
            SELECT
                to_regclass('procrastinate.procrastinate_jobs') IS NOT NULL,
                to_regclass('procrastinate.procrastinate_workers') IS NOT NULL,
                to_regclass('procrastinate.procrastinate_events') IS NOT NULL,
                to_regclass('procrastinate.procrastinate_periodic_defers') IS NOT NULL
            """
        ).fetchone()
    if present is not None and all(present):
        return
    if present is not None and any(present):
        raise RuntimeError("Procrastinate schema is partially installed")
    app = App(
        connector=PsycopgConnector(
            conninfo=dsn,
            kwargs={"options": "-c search_path=procrastinate,public"},
            min_size=1,
            max_size=2,
        ),
        import_paths=[],
    )
    async with app.open_async():
        await app.schema_manager.apply_schema_async()


def apply_queue_schema(dsn: str) -> None:
    asyncio.run(_apply(dsn))


__all__ = ["apply_queue_schema"]
