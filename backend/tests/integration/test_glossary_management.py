"""词库管理端点、发布事务与校对冻结版本的临时 PG17 集成验证。"""

import asyncio
import hashlib
import os
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from finintel.db.models import Creator, GlossaryVersion
from finintel.db.session import Database, DatabaseSettings
from finintel.transcription.candidates import load_seed, relevant_terms
from finintel.transcription.glossary_api import build_glossary_router
from finintel.transcription.real_correction import _dictionary, _glossary_ids

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_glossary_drafts_publication_and_frozen_versions() -> None:
    asyncio.run(_scenario())


async def _scenario() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    seed_path = ROOT / "config/ai/correction-glossary.yaml"
    seed = load_seed(seed_path)
    creator_id, other_id = uuid4(), uuid4()
    async with database.session_factory.begin() as db:
        db.add_all(
            [
                Creator(id=creator_id, name="词库管理试验甲"),
                Creator(id=other_id, name="词库管理试验乙"),
            ]
        )
    app = FastAPI()

    async def allow() -> None:
        pass

    app.include_router(
        build_glossary_router(
            database,
            seed_path,
            lambda data: hashlib.sha256(data).hexdigest(),
            require_session=allow,
            require_csrf=allow,
        )
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            initial = (await client.get("/glossary")).json()
            assert initial["state"] == "seed"
            assert initial["id"] is None
            assert initial["terms"]
            assert set(initial["call_counts"]) == {item["term"] for item in initial["terms"]}
            term: dict[str, object] = {
                "term": "测试术语",
                "cues": ["关联"],
                "approved_aliases": ["测试错词"],
            }

            async def create(
                owner: str | None, base: str | None, terms: list[dict[str, object]], key: str
            ) -> httpx.Response:
                return await client.post(
                    "/glossary/versions",
                    json={"creator_id": owner, "base_version_id": base, "terms": terms},
                    headers={"Idempotency-Key": key},
                )

            async def publish(id: str, tag: str, key: str) -> httpx.Response:
                return await client.post(
                    f"/glossary/versions/{id}/publish",
                    headers={"Idempotency-Key": key, "If-Match": tag},
                )

            async def discard(id: str, tag: str, key: str) -> httpx.Response:
                return await client.post(
                    f"/glossary/versions/{id}/discard",
                    headers={"Idempotency-Key": key, "If-Match": tag},
                )

            async def rollback(
                id: str,
                tag: str,
                expected: str,
                key: str,
                reason: str = "恢复首版词库",
            ) -> httpx.Response:
                return await client.post(
                    f"/glossary/versions/{id}/rollback",
                    json={"expected_published_version_id": expected, "reason": reason},
                    headers={"Idempotency-Key": key, "If-Match": tag},
                )

            key = str(uuid4())
            first = await create(None, None, [term], key)
            assert first.status_code == 200
            first_id = first.json()["id"]
            assert "call_counts" not in first.json()
            read = (await client.get(f"/glossary/versions/{first_id}")).json()
            assert read["call_counts"] == {"测试术语": 0}
            assert (await create(None, None, [term], key)).json()["id"] == first_id
            assert (await create(None, None, [], key)).status_code == 409
            competing = await create(None, None, [], str(uuid4()))
            assert competing.status_code == 200
            abandoned = await create(None, None, [term], str(uuid4()))
            assert abandoned.status_code == 200
            discard_key = str(uuid4())
            discarded = await discard(
                abandoned.json()["id"], abandoned.headers["etag"], discard_key
            )
            assert discarded.status_code == 200
            assert (
                await discard(abandoned.json()["id"], abandoned.headers["etag"], discard_key)
            ).status_code == 200
            assert (await client.get(f"/glossary/versions/{abandoned.json()['id']}")).json()[
                "state"
            ] == "discarded"
            assert (
                await publish(abandoned.json()["id"], abandoned.headers["etag"], str(uuid4()))
            ).status_code == 412
            discarded_read = await client.get(f"/glossary/versions/{abandoned.json()['id']}")
            assert (
                await publish(abandoned.json()["id"], discarded_read.headers["etag"], str(uuid4()))
            ).status_code == 409
            assert (await client.get("/glossary")).json() == initial
            async with database.session() as db:
                assert await _glossary_ids(db, creator_id) == ()
            publish_key = str(uuid4())
            assert (await publish(first_id, first.headers["etag"], publish_key)).status_code == 200
            assert (await publish(first_id, first.headers["etag"], publish_key)).status_code == 200
            assert (
                await publish(competing.json()["id"], competing.headers["etag"], str(uuid4()))
            ).status_code == 409
            assert (await client.get("/glossary")).json()["terms"] == [term]
            leftover = await create(None, first_id, [], str(uuid4()))
            assert leftover.status_code == 200
            assert (
                await discard(leftover.json()["id"], leftover.headers["etag"], str(uuid4()))
            ).status_code == 200
            assert (await client.get("/glossary")).json()["terms"] == [term]
            assert (await client.get(f"/glossary/versions/{leftover.json()['id']}")).json()[
                "state"
            ] == "discarded"
            assert (
                await client.get("/glossary/versions", params={"creator_id": str(other_id)})
            ).json() == {"items": []}
            personal: dict[str, object] = {
                "term": "专用术语",
                "cues": [],
                "approved_aliases": ["测试错词"],
            }
            draft = await create(str(creator_id), None, [personal], str(uuid4()))
            assert draft.status_code == 200
            personal_id = draft.json()["id"]
            assert (
                await publish(personal_id, draft.headers["etag"], str(uuid4()))
            ).status_code == 200
            async with database.session() as db:
                frozen = await _glossary_ids(db, creator_id)
                assert frozen == (UUID(first_id), UUID(personal_id))
                assert await _glossary_ids(db, other_id) == (UUID(first_id),)
                global_terms, personal_terms = await _dictionary(db, creator_id, frozen, seed)
                assert [item.term for item in global_terms] == [term["term"]]
                assert [item.term for item in personal_terms] == [personal["term"]]
                assert relevant_terms("测试错词", {}, global_terms, personal_terms)[2] == {}
            replacement = await create(None, first_id, [], str(uuid4()))
            assert replacement.status_code == 200
            assert (
                await publish(replacement.json()["id"], replacement.headers["etag"], str(uuid4()))
            ).status_code == 200
            assert (await client.get(f"/glossary/versions/{first_id}")).json()["state"] == "retired"
            assert (await client.get("/glossary")).json()["terms"] == []
            async with database.session() as db:
                assert (await _dictionary(db, creator_id, frozen, seed))[0] == global_terms
                assert (
                    await _dictionary(db, creator_id, await _glossary_ids(db, creator_id), seed)
                )[0] == ()
                active = await db.scalars(
                    select(GlossaryVersion).where(
                        GlossaryVersion.creator_id.is_(None), GlossaryVersion.state == "published"
                    )
                )
                assert len(active.all()) == 1
            recovered = await create(None, replacement.json()["id"], [term], str(uuid4()))
            assert (
                await publish(recovered.json()["id"], recovered.headers["etag"], str(uuid4()))
            ).status_code == 200
            assert (await client.get("/glossary")).json()["terms"] == [term]
            base = recovered.json()["id"]
            drafts = await asyncio.gather(
                create(None, base, [term], str(uuid4())),
                create(None, base, [], str(uuid4())),
            )
            assert [item.status_code for item in drafts] == [200, 200]
            outcomes = await asyncio.gather(
                *(publish(item.json()["id"], item.headers["etag"], str(uuid4())) for item in drafts)
            )
            assert sorted(item.status_code for item in outcomes) == [200, 409]
            current = (await client.get("/glossary")).json()
            target = await client.get(f"/glossary/versions/{first_id}")
            assert target.json()["state"] == "retired"
            key = str(uuid4())
            restored = await rollback(first_id, target.headers["etag"], current["id"], key)
            assert restored.status_code == 200
            assert (
                await rollback(first_id, target.headers["etag"], current["id"], key)
            ).status_code == 200
            assert (
                await rollback(
                    first_id,
                    target.headers["etag"],
                    current["id"],
                    str(uuid4()),
                    "恢复首版词库",
                )
            ).status_code == 409
            rolled_back = (await client.get("/glossary")).json()
            assert rolled_back["state"] == "published"
            assert rolled_back["id"] != current["id"]
            assert rolled_back["terms"] == [term]
            assert (await client.get(f"/glossary/versions/{first_id}")).json()["state"] == (
                "retired"
            )
            current_read = await client.get(f"/glossary/versions/{rolled_back['id']}")
            assert (
                await rollback(
                    rolled_back["id"],
                    current_read.headers["etag"],
                    rolled_back["id"],
                    str(uuid4()),
                )
            ).status_code == 409
    finally:
        await database.dispose()
