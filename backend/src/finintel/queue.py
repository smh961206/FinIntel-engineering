"""Accepted Procrastinate executor configuration with production gates."""

from procrastinate import App, PsycopgConnector


def create_queue_app(database_url: str) -> App:
    """Build a disconnected queue application for later runtime composition."""
    return App(
        connector=PsycopgConnector(conninfo=database_url),
        import_paths=[],
    )
