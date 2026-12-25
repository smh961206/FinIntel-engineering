import asyncio
from uuid import uuid4

from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.collection.accounts import archive_account
from finintel.db.models import PlatformAccount


class Capture:
    def __init__(self) -> None:
        self.statements: list[object] = []
        self.added: list[object] = []

    async def execute(self, statement: object) -> None:
        self.statements.append(statement)

    def add(self, row: object) -> None:
        self.added.append(row)


def test_archiving_account_removes_all_its_current_monitor_cursors() -> None:
    account = PlatformAccount(
        id=uuid4(),
        creator_id=uuid4(),
        platform="bilibili",
        external_uid="123",
        live_enabled=True,
        publication_enabled=True,
        room_binding_revision=4,
    )
    database = Capture()
    asyncio.run(archive_account(database, account))  # type: ignore[arg-type]

    assert account.archived_at is not None
    assert account.live_enabled is False
    assert account.publication_enabled is False
    assert account.room_binding_revision == 5
    assert len(database.statements) == 1
    dialect: type[Dialect] = postgresql.dialect
    sql = str(
        database.statements[0].compile(  # type: ignore[attr-defined]
            dialect=dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert sql.startswith("DELETE FROM finintel.monitor_cursors")
    assert f"monitor_cursors.account_id = '{account.id}'" in sql
    assert "monitor_cursors.account_id =" in sql
    assert "kind" not in sql
    assert len(database.added) == 1
