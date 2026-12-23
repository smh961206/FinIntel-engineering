"""Reviewed database maintenance commands.

This module never creates business tables from ORM metadata.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import psycopg

from finintel.db.queue_schema import apply_queue_schema


def _alembic_sql_dir() -> Path:
    configured = os.environ.get("FININTEL_ALEMBIC_INI")
    if configured:
        return Path(configured).resolve().parent / "alembic" / "sql"
    return Path.cwd() / "alembic" / "sql"


def _grant_sql() -> Path:
    return _alembic_sql_dir() / "post_queue_grants.sql"


def _dsn() -> str:
    dsn = os.environ.get("FININTEL_MAINTENANCE_DSN")
    if dsn is None or not dsn.startswith("postgresql://"):
        raise RuntimeError("FININTEL_MAINTENANCE_DSN must be a postgresql:// URL")
    return dsn


def grant_runtime_roles(dsn: str | None = None) -> None:
    """Apply minimum privileges after both migration systems are at head."""
    with psycopg.connect(dsn or _dsn(), autocommit=True) as connection:
        connection.execute(_grant_sql().read_text(encoding="utf-8"))
    print("PASS: owner/app/backup runtime grants applied")


def verify_database(
    *,
    dsn: str | None = None,
    expected_revision: str = "m301_0002",
    expected_business_tables: int = 82,
) -> None:
    with psycopg.connect(dsn or _dsn()) as connection:
        version = connection.execute("SELECT version_num FROM finintel.alembic_version").fetchone()
        if version is None or version[0] != expected_revision:
            raise RuntimeError(f"unexpected Alembic version: {version}")
        permissions = connection.execute(
            """
            SELECT
              has_function_privilege('finintel_collector',
                'finintel.commit_platform_auth(text,uuid,uuid,bytea,bytea,text)','EXECUTE')
              AND NOT has_function_privilege('finintel_app',
                'finintel.commit_platform_auth(text,uuid,uuid,bytea,bytea,text)','EXECUTE')
              AND NOT has_function_privilege('finintel_backup',
                'finintel.commit_platform_auth(text,uuid,uuid,bytea,bytea,text)','EXECUTE')
              AND has_column_privilege('finintel_collector', 'finintel.platform_credentials',
                                   'ciphertext', 'SELECT')
              AND has_column_privilege('finintel_collector', 'finintel.platform_credentials',
                                       'ciphertext', 'UPDATE')
              AND NOT has_column_privilege('finintel_app', 'finintel.platform_credentials',
                                           'ciphertext', 'SELECT')
              AND NOT has_any_column_privilege('finintel_app', 'finintel.platform_credentials',
                                               'INSERT,UPDATE')
              AND NOT has_table_privilege('finintel_collector', 'finintel.platform_credentials',
                                          'DELETE,TRUNCATE')
              AND NOT EXISTS (
                  SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE n.nspname IN ('finintel', 'procrastinate')
                    AND c.relkind IN ('r', 'p', 'v', 'm')
                    AND c.oid <> 'finintel.platform_credentials'::regclass
                    AND (has_any_column_privilege('finintel_collector', c.oid,
                                                  'SELECT,INSERT,UPDATE,REFERENCES')
                         OR has_table_privilege('finintel_collector', c.oid,
                                                'DELETE,TRUNCATE,TRIGGER'))
              )
            """
        ).fetchone()
        if permissions != (True,):
            raise RuntimeError("平台凭证数据库权限不符合 ADR-021")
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
    expected_total = expected_business_tables + 1
    if business_tables != (expected_total,):
        raise RuntimeError(
            f"expected {expected_business_tables} business tables + alembic version, "
            f"got {business_tables}"
        )
    if queue_tables is None or queue_tables[0] < 4:
        raise RuntimeError(f"expected Procrastinate schema tables, got {queue_tables}")
    if extensions != [("pg_trgm", "1.6"), ("vector", "1.0.0")]:
        raise RuntimeError(f"unexpected extension versions: {extensions}")
    print(
        f"PASS: {expected_revision}, {expected_business_tables} business tables, "
        "Procrastinate schema and extensions"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "command",
        choices=("apply-queue-schema", "grant-runtime", "verify"),
    )
    parser.add_argument("--expected-revision", default="m301_0002")
    parser.add_argument("--expected-business-tables", type=int, default=82)
    args = parser.parse_args()
    if args.command == "apply-queue-schema":
        apply_queue_schema(_dsn())
        print("PASS: Procrastinate 3.12.0 schema applied")
    elif args.command == "grant-runtime":
        grant_runtime_roles()
    else:
        verify_database(
            expected_revision=args.expected_revision,
            expected_business_tables=args.expected_business_tables,
        )


if __name__ == "__main__":
    main()
