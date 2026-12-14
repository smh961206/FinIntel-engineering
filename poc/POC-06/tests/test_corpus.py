from __future__ import annotations

from finintel_poc06.corpus import dataset_manifest, evaluation_queries, prepare_corpus


def test_controlled_finance_corpus_and_query_coverage() -> None:
    queries = evaluation_queries()
    counts: dict[str, int] = {}
    for query in queries:
        counts[query.kind] = counts.get(query.kind, 0) + 1
    assert len(queries) == 96
    assert counts["exact_code"] == 24
    assert counts["number"] == 16
    assert counts["paraphrase"] == 24
    assert counts["cross_blogger"] == 12
    assert counts["filter_as_of"] == 12
    assert counts["policy_term"] == 8

    chunks = prepare_corpus(10_000)
    manifest = dataset_manifest(chunks)
    assert manifest["chunk_count"] == 10_000
    assert manifest["query_count"] == 96
    assert manifest["duplicate_publication_pairs"] == 8
    assert len({chunk.chunk_id for chunk in chunks}) == len(chunks)
    assert manifest["filler_chunks"] == 10_000 - int(str(manifest["seed_chunks"]))
    assert manifest["synthetic_only"] is True

    by_id = {chunk.chunk_id: chunk for chunk in chunks}
    assert by_id["f001"].logical_content_id == "logic-001"
    assert by_id["d001"].logical_content_id == by_id["f001"].logical_content_id
    assert by_id["d001"].platform != by_id["f001"].platform
    assert by_id["x001"].available_at > by_id["x001"].published_at
    assert "600519" in by_id["x001"].exact_tokens
