"""One-shot owner migration for Alembic, Procrastinate and runtime grants."""

from __future__ import annotations

import os
from pathlib import Path

from alembic import command
from alembic.config import Config

from finintel.config.loader import load_effective_settings
from finintel.config.models import Role
from finintel.db.maintenance import grant_runtime_roles, verify_database
from finintel.db.queue_schema import apply_queue_schema
from finintel.app_runtime import (
    CURRENT_MIGRATION_REVISION,
    EXPECTED_BUSINESS_TABLES,
    database_url,
)
from finintel.secret_store.files import read_private_text


def main() -> None:
    settings = load_effective_settings(role=Role.MIGRATE)
    password = read_private_text(settings.deployment.database_password_file)
    sqlalchemy_url = database_url(settings, password)
    maintenance_url = sqlalchemy_url.replace("postgresql+psycopg://", "postgresql://", 1)
    os.environ["FININTEL_DATABASE_URL"] = sqlalchemy_url

    ini_path = Path(os.environ.get("FININTEL_ALEMBIC_INI", "alembic.ini")).resolve()
    if not ini_path.is_file():
        raise RuntimeError("Alembic configuration file is unavailable")
    command.upgrade(Config(str(ini_path)), "head")
    apply_queue_schema(maintenance_url)
    grant_runtime_roles(maintenance_url)
    verify_database(
        dsn=maintenance_url,
        expected_revision=CURRENT_MIGRATION_REVISION,
        expected_business_tables=EXPECTED_BUSINESS_TABLES,
    )
    print(f"PASS: one-shot migration completed at {CURRENT_MIGRATION_REVISION}")


if __name__ == "__main__":
    main()
