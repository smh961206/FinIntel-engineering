"""Deterministic extraction of immutable Alembic SQL migration assets."""

from __future__ import annotations

import os
import re
from pathlib import Path


def _sql_dir() -> Path:
    configured = os.environ.get("FININTEL_ALEMBIC_INI")
    if configured:
        return Path(configured).resolve().parent / "alembic" / "sql"
    return Path.cwd() / "alembic" / "sql"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def create_table_sql(table_names: tuple[str, ...]) -> str:
    source = _read(_sql_dir() / "base-schema-v0.3.sql")
    statements: list[str] = []
    for table_name in table_names:
        pattern = re.compile(rf"(?ms)^CREATE TABLE {re.escape(table_name)} \(.*?^\s*\);\n")
        match = pattern.search(source)
        if match is None:
            raise RuntimeError(f"missing CREATE TABLE {table_name}")
        statements.append(match.group(0).rstrip())
    return "\n\n".join(statements) + "\n"


def post_table_sql() -> str:
    source = _read(_sql_dir() / "base-schema-v0.3.sql")
    statements = re.findall(
        r"(?ms)^(?:"
        r"ALTER TABLE documents ADD CONSTRAINT[^;]+;"
        r"|CREATE (?:UNIQUE )?INDEX[^;]+;"
        r"|INSERT INTO event_cursor[^;]+;"
        r")\n",
        source,
    )
    if not statements:
        raise RuntimeError("missing post-table base schema statements")
    return "\n".join(statement.rstrip() for statement in statements) + "\n"


def runtime_v05_sql() -> str:
    source = _read(_sql_dir() / "runtime-extension-v0.5.sql")
    source = source.replace("BEGIN;\n", "", 1)
    if not source.rstrip().endswith("COMMIT;"):
        raise RuntimeError("unexpected runtime V0.5 SQL footer")
    return source.rstrip()[: -len("COMMIT;")].rstrip() + "\n"


__all__ = ["create_table_sql", "post_table_sql", "runtime_v05_sql"]
