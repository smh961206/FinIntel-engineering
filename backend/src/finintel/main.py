"""FastAPI application factory without business endpoints."""

from fastapi import FastAPI

from finintel import __version__


def create_app() -> FastAPI:
    """Create the deliberately minimal backend application."""
    return FastAPI(
        title="FinIntel API",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )


app = create_app()
