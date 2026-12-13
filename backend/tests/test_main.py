from finintel import __version__
from finintel.main import create_app


def test_application_is_minimal_and_disables_public_contracts() -> None:
    app = create_app()

    assert app.title == "FinIntel API"
    assert app.version == __version__
    assert app.openapi_url is None
    assert app.docs_url is None
    assert app.redoc_url is None
    assert not any(getattr(route, "path", "").startswith("/api/") for route in app.routes)
