from finintel import __version__
from finintel.main import create_app


def test_application_disables_public_docs_and_exposes_health_session_routes() -> None:
    app = create_app()

    assert app.title == "FinIntel API"
    assert app.version == __version__
    assert app.openapi_url is None
    assert app.docs_url is None
    assert app.redoc_url is None
    assert app.url_path_for("health") == "/api/v1/health"
    assert app.url_path_for("get_session") == "/api/v1/session"
    assert app.url_path_for("login") == "/api/v1/session/login"
    assert app.url_path_for("logout") == "/api/v1/session/logout"
