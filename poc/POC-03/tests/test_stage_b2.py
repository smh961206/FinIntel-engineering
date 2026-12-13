from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

import pytest
from finintel_poc03 import stage_b2
from playwright.sync_api import BrowserContext


@dataclass
class _Response:
    status: int
    headers: dict[str, str]
    payload: dict[str, Any] | None = None
    disposed: bool = False

    def body(self) -> bytes:
        import json

        return json.dumps(self.payload or {}).encode()

    def dispose(self) -> None:
        self.disposed = True


class _Request:
    def __init__(self, responses: list[_Response]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get(
        self,
        url: str,
        *,
        headers: dict[str, str],
        max_redirects: int,
        max_retries: int,
        timeout: int,
    ) -> _Response:
        assert (max_redirects, max_retries, timeout) == (0, 0, 30_000)
        self.calls.append((url, dict(headers)))
        return self.responses.pop(0)


class _Context:
    def __init__(self, responses: list[_Response]) -> None:
        self.request = _Request(responses)


def test_get_json_follows_validated_redirect_and_strips_cross_origin_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redirect_response = _Response(
        status=302,
        headers={"location": "https://api.example.com/next"},
    )
    success_response = _Response(status=200, headers={}, payload={"ok": True})
    context = _Context([redirect_response, success_response])
    validated: list[str] = []
    monkeypatch.setattr(stage_b2, "_validated_api_url", validated.append)

    payload, redirects = stage_b2._get_json(
        cast(BrowserContext, context),
        "https://live.example.com/start",
        headers={
            "Referer": "https://live.example.com/room",
            "Authorization": "secret",
            "Cookie": "session=secret",
        },
    )

    assert payload == {"ok": True}
    assert redirects == 1
    assert validated == [
        "https://live.example.com/start",
        "https://api.example.com/next",
    ]
    assert context.request.calls[1][1] == {"Referer": "https://live.example.com/room"}
    assert redirect_response.disposed is True
    assert success_response.disposed is True


def test_get_json_stops_after_redirect_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    context = _Context(
        [
            _Response(
                status=302,
                headers={"location": f"https://api.example.com/{index + 1}"},
            )
            for index in range(stage_b2.MAX_API_REDIRECTS + 1)
        ]
    )
    monkeypatch.setattr(stage_b2, "_validated_api_url", lambda _url: None)

    with pytest.raises(ValueError, match="redirect limit exceeded"):
        stage_b2._get_json(
            cast(BrowserContext, context),
            "https://api.example.com/0",
            headers={},
        )
