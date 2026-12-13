"""Reviewed database maintenance commands.

This module never creates business tables from ORM metadata.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import psycopg

from finintel.db.queue_schema import apply_queue_schema

GRANT_SQL = Path(__file__).resolve().parents[3] / "alembic" / "sql" / "post_queue_grants.sql"


def _dsn() -> str:
    dsn = os.environ.get("FININTEL_MAINTENANCE_DSN")
    if dsn is None or not dsn.startswith("postgresql://"):
        raise RuntimeError("FININTEL_MAINTENANCE_DSN must be a postgresql:// URL")
    return dsn


def grant_runtime_roles() -> None:
    """Apply minimum privileges after both migration systems are at head."""
    with psycopg.connect(_dsn(), autocommit=True) as connection:
        connection.execute(GRANT_SQL.read_text(encoding="utf-8"))
    print("PASS: owner/app/backup runtime grants applied")


def verify_database() -> None:
    with psycopg.connect(_dsn()) as connection:
        version = connection.execute("SELECT version_num FROM finintel.alembic_version").fetchone()
        if version is None or version[0] != "m002_0008":
            raise RuntimeError(f"unexpected Alembic version: {version}")
        business_tables = connection.execute(
            """
            SELECT count(*)
            FROM pg_class AS c
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'finintel' AND c.relkind = 'r'
            """
        ).fetchone()
        queue_tables = connection.execute(
            """
            SELECT count(*)
            FROM pg_class AS c
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'procrastinate' AND c.relkind = 'r'
            """
        ).fetchone()
        extensions = connection.execute(
            """
            SELECT extname, extversion
            FROM pg_extension
            WHERE extname IN ('vector','pg_trgm')
            ORDER BY extname
            """
        ).fetchall()
    if business_tables != (81,):
        raise RuntimeError(f"expected 80 business tables + alembic version, got {business_tables}")
    if queue_tables is None or queue_tables[0] < 4:
        raise RuntimeError(f"expected Procrastinate schema tables, got {queue_tables}")
    if extensions != [("pg_trgm", "1.6"), ("vector", "1.0.0")]:
        raise RuntimeError(f"unexpected extension versions: {extensions}")
    print("PASS: m002_0008, 80 business tables, Procrastinate schema and extensions")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "command",
        choices=("apply-queue-schema", "grant-runtime", "verify"),
    )
    args = parser.parse_args()
    if args.command == "apply-queue-schema":
        apply_queue_schema(_dsn())
        print("PASS: Procrastinate 3.12.0 schema applied")
    elif args.command == "grant-runtime":
        grant_runtime_roles()
    else:
        verify_database()


if __name__ == "__main__":
    main()
