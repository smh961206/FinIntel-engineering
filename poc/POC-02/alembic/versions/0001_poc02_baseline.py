"""POC-02 baseline SQL bridge

This revision proves that the reviewed baseline and runtime extension can be
driven by Alembic. It is a disposable-POC bridge, not the M0-02 production
migration split. The source SQL documents remain unchanged.
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "poc02_0001"
down_revision = None
branch_labels = None
depends_on = None

REPO_ROOT = Path(__file__).resolve().parents[4]
BASE_SQL = REPO_ROOT / "docs/architecture/database/schema.sql"
RUNTIME_SQL = REPO_ROOT / "docs/architecture/database/runtime-extension-v0.5.sql"


def _without_transaction_wrapper(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    if not text.lstrip().upper().startswith("--"):
        raise RuntimeError(f"unexpected SQL header: {path}")
    text = text.replace("\nBEGIN;\n", "\n", 1)
    if not text.rstrip().endswith("COMMIT;"):
        raise RuntimeError(f"unexpected SQL footer: {path}")
    return text.rstrip()[: -len("COMMIT;")].rstrip() + "\n"


def upgrade() -> None:
    # Both extensions are pre-created by the cluster administrator. The source
    # script keeps IF NOT EXISTS so a non-superuser migration role can proceed.
    op.execute(_without_transaction_wrapper(BASE_SQL))
    op.execute(_without_transaction_wrapper(RUNTIME_SQL))


def downgrade() -> None:
    raise RuntimeError("POC-02 baseline is disposable; recreate the test database")
