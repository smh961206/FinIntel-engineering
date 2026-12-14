from __future__ import annotations

import os

import numpy as np
import pytest
from finintel_poc06.corpus import prepare_corpus
from finintel_poc06.database import RetrievalDatabase
from finintel_poc06.models import QueryFilter, parse_utc


@pytest.mark.database
def test_real_pgvector_filters_model_isolation_and_filtered_hnsw_fallback() -> None:
    dsn = os.environ.get("POC06_DSN")
    if not dsn:
        pytest.skip("POC06_DSN is not set")
    chunks = prepare_corpus(60)
    rng = np.random.default_rng(606)
    vectors = rng.normal(size=(len(chunks), 4)).astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)

    db = RetrievalDatabase(dsn)
    try:
        db.reset_schema()
        primary = db.register_model("test-primary", 4, {"purpose": "database-test"})
        secondary = db.register_model("test-secondary", 3, {"purpose": "database-test"})
        db.load_corpus(chunks, vectors, primary)
        db.insert_single_embedding("f001", secondary, np.array([1.0, 0.0, 0.0], dtype=np.float32))

        query = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        as_of = QueryFilter(as_of=parse_utc("2026-11-01T23:59:59+08:00"))
        hits = db.exact_vector_search(query, primary, as_of, limit=100)
        assert hits
        assert "x001" not in {hit.chunk_id for hit in hits}
        assert all(hit.channel == "vector_exact" for hit in hits)
        chunk_by_id = {chunk.chunk_id: chunk for chunk in chunks}
        assert all(
            chunk_by_id[hit.chunk_id].available_at <= as_of.as_of  # type: ignore[operator]
            for hit in hits
        )

        creator_filter = QueryFilter(creators=("顾岚",))
        exact_hits = db.exact_token_search(["600519"], primary, creator_filter)
        assert exact_hits
        assert {hit.chunk_id for hit in exact_hits} == {"x002"}
        assert all(hit.chunk_id != "f001" for hit in exact_hits)

        # Secondary model rows must never enter a primary-model search.
        secondary_hits = db.exact_vector_search(
            np.array([1.0, 0.0, 0.0], dtype=np.float32),
            secondary,
            QueryFilter(creators=("林衡",)),
        )
        assert secondary_hits
        assert all(hit.chunk_id == "f001" for hit in secondary_hits)
        all_primary = db.exact_vector_search(query, primary, limit=100)
        assert len(all_primary) == len(chunks)
        assert len({hit.chunk_id for hit in all_primary}) == len(chunks)

        db.create_hnsw_index(primary, m=8, ef_construction=16)
        selective = QueryFilter(platforms=("bilibili",), creators=("顾岚",), as_of=as_of.as_of)
        outcome = db.hnsw_vector_search(
            query,
            primary,
            selective,
            limit=50,
            ef_search=40,
            force_index=True,
        )
        assert outcome.used_exact_fallback is True
        assert outcome.hits
        assert all(hit.chunk_id.startswith(("f", "d", "x")) for hit in outcome.hits)
        for hit in outcome.hits:
            matching = next(chunk for chunk in chunks if chunk.chunk_id == hit.chunk_id)
            assert matching.creator == "顾岚"
            assert matching.platform == "bilibili"
            assert matching.available_at <= as_of.as_of  # type: ignore[operator]
    finally:
        db.close()
