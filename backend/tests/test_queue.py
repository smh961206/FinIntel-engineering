from importlib.metadata import version

from procrastinate import PsycopgConnector

from finintel.queue import create_queue_app


def test_accepted_procrastinate_executor_uses_locked_psycopg() -> None:
    app = create_queue_app("postgresql://finintel_app@127.0.0.1:5432/finintel")

    assert version("procrastinate") == "3.12.0"
    assert isinstance(app.connector, PsycopgConnector)
