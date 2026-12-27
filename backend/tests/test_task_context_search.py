"""任务中心搜索的集合查询和字面匹配回归，只用内存合成数据。"""

from collections.abc import Iterator

import pytest
from sqlalchemy import Connection, Text, cast, create_engine, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.db.models import Content, Task
from finintel.runtime.service import task_search_filter
from finintel.runtime.task_context import context_search
from finintel.runtime.task_filters import TaskFilters

PG_DIALECT: type[Dialect] = postgresql.dialect


@pytest.mark.parametrize("word", ["海风", "已完成", "抖音", "B站", "O'Reilly"])
def test_context_lookup_is_independent_of_outer_tables(word: str) -> None:
    query = (
        select(Task.id)
        .outerjoin(Content, Content.id == Task.content_id)
        .where(context_search(word))
    )
    sql = " ".join(str(query.compile(dialect=PG_DIALECT())).split())
    outer, separator, lookup = sql.partition(
        "finintel.tasks.content_id IN (SELECT finintel.contents.id FROM "
    )
    assert separator
    assert "finintel.tasks.content_id IS NOT NULL" in outer
    assert "finintel.contents JOIN finintel.creators" in lookup
    assert "finintel.tasks" not in lookup
    assert word.lower() not in sql.lower()


@pytest.fixture
def db() -> Iterator[Connection]:
    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        conn.exec_driver_sql("ATTACH DATABASE ':memory:' AS finintel")
        conn.exec_driver_sql("CREATE TABLE finintel.settings (id TEXT, key TEXT)")
        conn.exec_driver_sql("CREATE TABLE finintel.creators (id TEXT, name TEXT)")
        conn.exec_driver_sql(
            "CREATE TABLE finintel.contents (id TEXT, creator_id TEXT, title TEXT)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE finintel.live_sessions (id TEXT, content_id TEXT, "
            "platform_title TEXT, account_id TEXT)"
        )
        conn.exec_driver_sql("CREATE TABLE finintel.platform_accounts (id TEXT, platform TEXT)")
        conn.exec_driver_sql("""CREATE TABLE finintel.tasks (
            id TEXT, content_id TEXT, state TEXT, kind TEXT, control TEXT, control_reason TEXT,
            updated_at TEXT, available_at TEXT)""")
        conn.exec_driver_sql(
            "INSERT INTO finintel.settings VALUES ('x', 'history.deleted.task.hidden')"
        )
        conn.exec_driver_sql("INSERT INTO finintel.creators VALUES ('a','海风'), ('b','其他')")
        conn.exec_driver_sql("""INSERT INTO finintel.contents VALUES
            ('one','a','旧标题'), ('two','b','回退标题'), ('three','a','O''Reilly 100%_原文')""")
        conn.exec_driver_sql("""INSERT INTO finintel.live_sessions VALUES
            ('1','one','运行中专场','dy'), ('2','two','','bl')""")
        conn.exec_driver_sql(
            "INSERT INTO finintel.platform_accounts VALUES ('dy','douyin'),('bl','bilibili')"
        )
        conn.exec_driver_sql("""INSERT INTO finintel.tasks (id,content_id,state,kind) VALUES
            ('live','one','FAILED','stage'),('hidden','one','RUNNING','stage'),
            ('fallback','two','FAILED','stage'),('post','three','FAILED','stage'),
            ('standalone',NULL,'RUNNING','offline'),('other','missing','FAILED','海风')""")
        for name in ("timezone", "to_char"):
            conn.connection.create_function(name, 2, lambda *_: None)
        yield conn
    engine.dispose()


def test_underscore_is_literal_in_context_and_bound_in_full_postgres_query(db: Connection) -> None:
    # 单独的下划线也会命中状态别名，完整状态投影依赖 PostgreSQL JSONPATH。
    query = select(cast(Task.id, Text)).where(context_search("_"))
    assert set(db.scalars(query)) == {"post"}
    predicate = task_search_filter("_")
    assert predicate is not None
    compiled = select(Task.id).where(predicate).compile(dialect=PG_DIALECT())
    assert r"%\_%" in compiled.params.values()


def test_null_context_is_false_even_when_negated(db: Connection) -> None:
    query = select(cast(Task.id, Text)).where(~context_search("海风"))
    assert set(db.scalars(query)) == {"standalone", "fallback", "other"}


@pytest.mark.parametrize(
    ("term", "expected"),
    [
        ("海风", {"live", "post", "other"}),
        ("海风 抖音", {"live"}),
        ("B站 回退标题", {"fallback"}),
        ("旧标题", set()),
        ("运行中", {"live", "standalone"}),
        ("offline", {"standalone"}),
        ("O'Reilly", {"post"}),
        ("100%_", {"post"}),
        ("%", {"post"}),
        ("%' OR 1=1", set()),
    ],
)
def test_visible_task_search_keeps_field_union_and_word_intersection(
    db: Connection, term: str, expected: set[str]
) -> None:
    predicate = task_search_filter(term)
    assert predicate is not None
    query = TaskFilters(q=term).query().with_only_columns(cast(Task.id, Text)).where(predicate)
    assert set(db.scalars(query)) == expected
