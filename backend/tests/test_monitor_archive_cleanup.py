import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.collection.accounts import archive_account
from finintel.db.models import MonitorCursor, PlatformAccount


class Capture:
    def __init__(self, cursors: list[MonitorCursor]) -> None:
        self.cursors = cursors
        self.deleted: list[MonitorCursor] = []
        self.statements: list[object] = []
        self.added: list[object] = []

    async def scalars(self, statement: object) -> list[MonitorCursor]:
        self.statements.append(statement)
        return self.cursors

    async def delete(self, row: MonitorCursor) -> None:
        self.deleted.append(row)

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
    live = MonitorCursor(
        account_id=account.id, kind="live", state="UNKNOWN", cursor_data={"last_known": "LIVE"}
    )
    publication = MonitorCursor(
        account_id=account.id,
        kind="publication",
        state="UNKNOWN",
        cursor_data={"reason": "LIMITED"},
        next_poll_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    database = Capture([live, publication])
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
    assert "FROM finintel.monitor_cursors" in sql
    assert sql.endswith("FOR UPDATE")
    assert f"monitor_cursors.account_id = '{account.id}'" in sql
    assert "monitor_cursors.account_id =" in sql
    assert "kind" not in sql.split("WHERE")[1]
    assert database.deleted == [live, publication]
    assert len(database.added) == 1
