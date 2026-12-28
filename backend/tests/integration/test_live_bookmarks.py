"""临时 PG17 验证跨浏览器收藏和冲突，不访问生产数据。"""

import asyncio
import os
from uuid import uuid4

import pytest
from fastapi import FastAPI, Header, HTTPException
from httpx import ASGITransport, AsyncClient
from live_fixture import create_live

from finintel.db.session import Database, DatabaseSettings
from finintel.recording.bookmarks import build_bookmark_router

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_live_bookmark_sync() -> None:
    asyncio.run(_sync())


async def _sync() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, _, sid = await create_live(database)
        _, _, other = await create_live(database)
        app = FastAPI()

        async def session(cookie: str = Header("")) -> None:
            if cookie != "fixture":
                raise HTTPException(401)

        async def csrf(x_csrf_token: str = Header("")) -> None:
            if x_csrf_token != "fixture":
                raise HTTPException(403)

        app.include_router(build_bookmark_router(database, session, csrf))
        url = f"/live-sessions/{sid}/bookmarks"
        headers = {"Cookie": "fixture", "X-CSRF-Token": "fixture"}
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture") as left,
            AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture") as right,
        ):
            assert (await left.get(url)).status_code == 401
            assert (
                await left.get(f"/live-sessions/{uuid4()}/bookmarks", headers=headers)
            ).status_code == 404
            first = await left.get(url, headers=headers)
            assert first.json() == {"revision": 0, "items": []}
            headers["If-Match"] = first.headers["etag"]
            change = {"action": "add", "times": [1200], "note": ""}
            assert (
                await left.put(url, headers={**headers, "X-CSRF-Token": "wrong"}, json=change)
            ).status_code == 403
            both = await asyncio.gather(
                left.put(url, headers=headers, json=change),
                right.put(url, headers=headers, json=change),
            )
            assert sorted(r.status_code for r in both) == [200, 412]
            current = await right.get(url, headers=headers)
            assert current.json()["items"] == [{"ms": 1200, "note": ""}]
            headers["If-Match"] = current.headers["etag"]
            note = {"action": "note", "times": [1200], "note": "  复盘净利率  "}
            edited = await right.put(url, headers=headers, json=note)
            assert edited.status_code == 200
            assert (
                await left.put(url, headers=headers, json={**note, "note": "旧稿"})
            ).status_code == 412
            headers["If-Match"] = edited.headers["etag"]
            assert (
                await left.put(url, headers=headers, json={**note, "note": "长" * 501})
            ).status_code == 422
            merged = await left.put(
                url,
                headers=headers,
                json={"action": "merge", "times": [1450, 300, 301], "note": ""},
            )
            assert merged.json()["items"] == [
                {"ms": 300, "note": ""},
                {"ms": 1200, "note": "复盘净利率"},
            ]
            headers["If-Match"] = merged.headers["etag"]
            removed = await right.put(url, headers=headers, json={**change, "action": "remove"})
            headers["If-Match"] = removed.headers["etag"]
            old = await left.put(url, headers=headers, json={**change, "action": "merge"})
            assert (
                old.json() == removed.json() == {"revision": 4, "items": [{"ms": 300, "note": ""}]}
            )
            restored = await right.put(url, headers=headers, json=change)
            assert restored.json()["items"][1] == {"ms": 1200, "note": ""}
            assert (
                await right.get(f"/live-sessions/{other}/bookmarks", headers=headers)
            ).json() == first.json()
    finally:
        await database.dispose()
