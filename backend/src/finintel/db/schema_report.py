"""Generate a machine-readable inventory of the migrated PostgreSQL schema."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import psycopg


def _dsn() -> str:
    value = os.environ.get("FININTEL_MAINTENANCE_DSN")
    if value is None or not value.startswith("postgresql://"):
        raise RuntimeError("FININTEL_MAINTENANCE_DSN must be a postgresql:// URL")
    return value


def _rows(
    connection: psycopg.Connection[Any],
    query: str,
) -> list[dict[str, Any]]:
    cursor = connection.execute(query)
    if cursor.description is None:
        return []
    names = [column.name for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def build_report() -> dict[str, Any]:
    with psycopg.connect(_dsn()) as connection:
        server = connection.execute(
            "SELECT current_setting('server_version'), current_setting('server_version_num')"
        ).fetchone()
        columns = _rows(
            connection,
            """
            SELECT table_name, column_name, data_type, udt_name,
                   is_nullable, column_default, is_generated
            FROM information_schema.columns
            WHERE table_schema = 'finintel'
              AND table_name <> 'alembic_version'
            ORDER BY table_name, ordinal_position
            """,
        )
        constraints = _rows(
            connection,
            """
            SELECT rel.relname AS table_name,
                   con.conname AS constraint_name,
                   con.contype AS constraint_type,
                   pg_get_constraintdef(con.oid, true) AS definition
            FROM pg_constraint AS con
            JOIN pg_class AS rel ON rel.oid = con.conrelid
            JOIN pg_namespace AS n ON n.oid = rel.relnamespace
            WHERE n.nspname = 'finintel'
              AND rel.relname <> 'alembic_version'
            ORDER BY rel.relname, con.conname
            """,
        )
        indexes = _rows(
            connection,
            """
            SELECT tablename AS table_name, indexname AS index_name, indexdef AS definition
            FROM pg_indexes
            WHERE schemaname = 'finintel'
              AND tablename <> 'alembic_version'
            ORDER BY tablename, indexname
            """,
        )
        triggers = _rows(
            connection,
            """
            SELECT event_object_table AS table_name, trigger_name,
                   action_timing, event_manipulation
            FROM information_schema.triggers
            WHERE trigger_schema = 'finintel'
              AND event_object_table <> 'alembic_version'
            ORDER BY event_object_table, trigger_name, event_manipulation
            """,
        )
        extensions = _rows(
            connection,
            """
            SELECT extname, extversion
            FROM pg_extension
            WHERE extname IN ('vector','pg_trgm')
            ORDER BY extname
            """,
        )
        revision = connection.execute("SELECT version_num FROM finintel.alembic_version").fetchone()
        queue_tables = _rows(
            connection,
            """
            SELECT c.relname AS table_name
            FROM pg_class AS c
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'procrastinate' AND c.relkind = 'r'
            ORDER BY c.relname
            """,
        )

    table_names = sorted({str(row["table_name"]) for row in columns})
    report: dict[str, Any] = {
        "version": "1.0",
        "scope": "linux/arm64 disposable PostgreSQL 17.12 integration run",
        "server_version": None if server is None else server[0],
        "server_version_num": None if server is None else int(server[1]),
        "alembic_revision": None if revision is None else revision[0],
        "extensions": extensions,
        "business_table_count": len(table_names),
        "business_table_names": table_names,
        "columns": columns,
        "constraints": constraints,
        "indexes": indexes,
        "triggers": triggers,
        "procrastinate_tables": queue_tables,
    }
    encoded = json.dumps(report, sort_keys=True, ensure_ascii=False).encode()
    report["inventory_sha256"] = hashlib.sha256(encoded).hexdigest()
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = build_report()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(
        f"PASS: schema inventory wrote {report['business_table_count']} tables "
        f"at revision {report['alembic_revision']}"
    )


if __name__ == "__main__":
    main()
