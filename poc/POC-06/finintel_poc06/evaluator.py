from __future__ import annotations

import hashlib
import json
import platform
import resource
import statistics
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import numpy as np
import psutil
from numpy.typing import NDArray

from finintel_poc06.corpus import dataset_manifest, evaluation_queries
from finintel_poc06.database import ModelRegistration, RetrievalDatabase
from finintel_poc06.embedder import BgeSmallZhEmbedder, ModelIdentity
from finintel_poc06.finance import FinanceTokenizer, rrf_fuse
from finintel_poc06.metrics import (
    latency_summary,
    mrr_at_k,
    ndcg_at_k,
    recall_at_k,
)
from finintel_poc06.models import ChunkRecord, EvalQuery, FusedHit, QueryFilter, RankedHit


def _unique_ids(hits: list[RankedHit] | list[FusedHit]) -> list[str]:
    values: list[str] = []
    seen: set[str] = set()
    for hit in hits:
        if hit.logical_content_id not in seen:
            seen.add(hit.logical_content_id)
            values.append(hit.logical_content_id)
    return values


def _filter_allows(chunk: ChunkRecord, query_filter: QueryFilter) -> bool:
    if query_filter.creators and chunk.creator not in query_filter.creators:
        return False
    if query_filter.platforms and chunk.platform not in query_filter.platforms:
        return False
    if query_filter.published_from and chunk.published_at < query_filter.published_from:
        return False
    if query_filter.published_to and chunk.published_at > query_filter.published_to:
        return False
    return not (query_filter.as_of and chunk.available_at > query_filter.as_of)


@dataclass(frozen=True, slots=True)
class EncodedQuery:
    query: EvalQuery
    vector: NDArray[np.float32]
    encode_ms: float


@dataclass(frozen=True, slots=True)
class PipelineOutput:
    query_id: str
    pipeline: str
    logical_ids: tuple[str, ...]
    elapsed_ms: float


def encode_evaluation_queries(
    embedder: BgeSmallZhEmbedder,
    queries: tuple[EvalQuery, ...],
) -> list[EncodedQuery]:
    warmup = embedder.encode_queries(["检索预热"])
    if warmup.shape != (1, embedder.identity.dimensions):
        raise AssertionError("unexpected warmup embedding shape")
    encoded: list[EncodedQuery] = []
    for query in queries:
        started = time.perf_counter()
        vector = embedder.encode_queries([query.text])[0]
        elapsed_ms = (time.perf_counter() - started) * 1000
        encoded.append(EncodedQuery(query=query, vector=vector, encode_ms=elapsed_ms))
    return encoded


def evaluate_retrieval(
    db: RetrievalDatabase,
    model: ModelRegistration,
    chunks: tuple[ChunkRecord, ...],
    encoded_queries: list[EncodedQuery],
    tokenizer: FinanceTokenizer,
) -> dict[str, Any]:
    chunks_by_id = {chunk.chunk_id: chunk for chunk in chunks}
    outputs: list[PipelineOutput] = []
    raw_violations = 0
    fused_violations = 0
    future_leaks = 0
    channel_hit_counts: dict[str, int] = {}
    channel_timings: dict[str, list[float]] = {
        "vector": [],
        "lexical": [],
        "trigram": [],
        "exact_token": [],
    }
    fusion_examples: list[dict[str, object]] = []

    for encoded in encoded_queries:
        query = encoded.query
        started = time.perf_counter()
        channel_started = time.perf_counter()
        vector_hits = db.exact_vector_search(encoded.vector, model, query.filters, limit=50)
        vector_db_ms = (time.perf_counter() - channel_started) * 1000
        channel_timings["vector"].append(vector_db_ms)
        channel_started = time.perf_counter()
        lexical_hits = db.lexical_search(
            list(tokenizer.segment(query.text)), model, query.filters, limit=50
        )
        lexical_db_ms = (time.perf_counter() - channel_started) * 1000
        channel_timings["lexical"].append(lexical_db_ms)
        channel_started = time.perf_counter()
        trigram_hits = db.trigram_search(query.text, model, query.filters, limit=50)
        trigram_db_ms = (time.perf_counter() - channel_started) * 1000
        channel_timings["trigram"].append(trigram_db_ms)
        channel_started = time.perf_counter()
        exact_hits = db.exact_token_search(
            list(tokenizer.exact_tokens(query.text)), model, query.filters, limit=50
        )
        exact_db_ms = (time.perf_counter() - channel_started) * 1000
        channel_timings["exact_token"].append(exact_db_ms)
        channels = {
            "vector": vector_hits,
            "lexical": lexical_hits,
            "trigram": trigram_hits,
            "exact_token": exact_hits,
        }
        for name, hits in channels.items():
            channel_hit_counts[name] = channel_hit_counts.get(name, 0) + len(hits)
            for hit in hits:
                if not _filter_allows(chunks_by_id[hit.chunk_id], query.filters):
                    raw_violations += 1
                if query.query_id == "flt-10" and hit.chunk_id == "x001":
                    future_leaks += 1
        fused = rrf_fuse(channels, top_n=20, max_per_creator=2)
        elapsed_ms = (time.perf_counter() - started) * 1000 + encoded.encode_ms
        for fused_hit in fused:
            if not _filter_allows(chunks_by_id[fused_hit.chunk_id], query.filters):
                fused_violations += 1
            if query.query_id == "flt-10" and fused_hit.chunk_id == "x001":
                future_leaks += 1

        outputs.append(
            PipelineOutput(
                query_id=query.query_id,
                pipeline="vector_only",
                logical_ids=tuple(_unique_ids(vector_hits)[:20]),
                elapsed_ms=encoded.encode_ms + vector_db_ms,
            )
        )
        outputs.append(
            PipelineOutput(
                query_id=query.query_id,
                pipeline="lexical_only",
                logical_ids=tuple(_unique_ids(lexical_hits)[:20]),
                elapsed_ms=encoded.encode_ms + lexical_db_ms,
            )
        )
        outputs.append(
            PipelineOutput(
                query_id=query.query_id,
                pipeline="rrf_hybrid",
                logical_ids=tuple(_unique_ids(fused)),
                elapsed_ms=elapsed_ms,
            )
        )
        plain_fused = rrf_fuse(channels, top_n=20, max_per_creator=None)
        outputs.append(
            PipelineOutput(
                query_id=query.query_id,
                pipeline="rrf_hybrid_no_diversity",
                logical_ids=tuple(_unique_ids(plain_fused)),
                elapsed_ms=elapsed_ms,
            )
        )
        if query.query_id in {"code-01", "num-01", "cmp-05", "flt-10"}:
            fusion_examples.append(
                {
                    "query_id": query.query_id,
                    "query": query.text,
                    "channel_sizes": {name: len(hits) for name, hits in channels.items()},
                    "fused": [
                        {
                            "logical_content_id": hit.logical_content_id,
                            "chunk_id": hit.chunk_id,
                            "creator": hit.creator,
                            "score": round(hit.score, 8),
                            "sources": [
                                {"platform": item[0], "source_content_id": item[1]}
                                for item in hit.sources
                            ],
                            "contributions": [
                                {"channel": name, "score": round(score, 8)}
                                for name, score in hit.contributions
                            ],
                        }
                        for hit in fused[:5]
                    ],
                }
            )

    queries = evaluation_queries()
    metrics = score_outputs(queries, outputs)
    return {
        "schema": "finintel.poc06.retrieval-eval.v1",
        "dataset_sha256": dataset_manifest(chunks)["sha256"],
        "mode": "EXACT_VECTOR_THEORETICAL_BASELINE_FOR_QUALITY",
        "synthetic_only": True,
        "rrf": {
            "formula": "sum(1 / (60 + rank_i)) over channels",
            "rank_constant": 60,
            "channel_limit": 50,
            "top_n": 20,
            "dedupe_key": "logical_content_id",
            "creator_diversity_cap": 2,
            "multi_source_preserved": True,
        },
        "metrics": metrics,
        "filter_leakage": {
            "raw_channel_violations": raw_violations,
            "fused_violations": fused_violations,
            "as_of_future_distractor_leaks": future_leaks,
            "expected": 0,
        },
        "channel_hit_counts": channel_hit_counts,
        "channel_latency_ms": {
            name: latency_summary(values) for name, values in channel_timings.items()
        },
        "fusion_examples": fusion_examples,
        "per_query": [_query_record(query, outputs) for query in queries],
    }


def score_outputs(
    queries: tuple[EvalQuery, ...],
    outputs: list[PipelineOutput],
) -> dict[str, Any]:
    by_pipeline: dict[str, dict[str, PipelineOutput]] = {}
    for output in outputs:
        by_pipeline.setdefault(output.pipeline, {})[output.query_id] = output
    result: dict[str, Any] = {}
    for pipeline, per_query in by_pipeline.items():
        recalls_20: list[float] = []
        recalls_10: list[float] = []
        mrrs: list[float] = []
        ndcgs: list[float] = []
        exact_recalls: list[float] = []
        latencies: list[float] = []
        by_kind: dict[str, list[float]] = {}
        for query in queries:
            output = per_query[query.query_id]
            recall20 = recall_at_k(output.logical_ids, query.gold_logical_ids, 20)
            recalls_20.append(recall20)
            recalls_10.append(recall_at_k(output.logical_ids, query.gold_logical_ids, 10))
            mrrs.append(mrr_at_k(output.logical_ids, query.gold_logical_ids, 10))
            ndcgs.append(ndcg_at_k(output.logical_ids, query.gold_logical_ids, 10))
            if query.kind == "exact_code":
                exact_recalls.append(recall_at_k(output.logical_ids, query.gold_logical_ids, 10))
            latencies.append(output.elapsed_ms)
            by_kind.setdefault(query.kind, []).append(recall20)
        result[pipeline] = {
            "query_count": len(queries),
            "recall_at_10": round(statistics.fmean(recalls_10), 6),
            "recall_at_20": round(statistics.fmean(recalls_20), 6),
            "exact_code_recall_at_10": round(statistics.fmean(exact_recalls), 6),
            "mrr_at_10": round(statistics.fmean(mrrs), 6),
            "ndcg_at_10": round(statistics.fmean(ndcgs), 6),
            "recall_at_20_by_kind": {
                kind: round(statistics.fmean(values), 6) for kind, values in sorted(by_kind.items())
            },
            "latency_ms": latency_summary(latencies),
        }
    return result


def _query_record(
    query: EvalQuery,
    outputs: list[PipelineOutput],
) -> dict[str, object]:
    pipelines: dict[str, object] = {}
    for pipeline in (
        "vector_only",
        "lexical_only",
        "rrf_hybrid",
        "rrf_hybrid_no_diversity",
    ):
        output = next(
            item
            for item in outputs
            if item.query_id == query.query_id and item.pipeline == pipeline
        )
        pipelines[pipeline] = {
            "top20": list(output.logical_ids),
            "elapsed_ms": round(output.elapsed_ms, 3),
            "recall_at_20": round(recall_at_k(output.logical_ids, query.gold_logical_ids, 20), 6),
        }
    return {
        "query_id": query.query_id,
        "kind": query.kind,
        "text": query.text,
        "gold_logical_ids": list(query.gold_logical_ids),
        "filters": {
            key: value.isoformat() if isinstance(value, datetime) else value
            for key, value in asdict(query.filters).items()
            if value not in ((), None)
        },
        "pipelines": pipelines,
    }


def benchmark_vectors(
    db: RetrievalDatabase,
    model: ModelRegistration,
    encoded_queries: list[EncodedQuery],
    *,
    repetitions: int = 3,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run exact baseline before an index exists and return reusable exact rankings."""

    exact_ids: dict[str, tuple[str, ...]] = {}
    exact_timings: list[float] = []
    for encoded in encoded_queries:
        command_started = time.perf_counter()
        hits = db.exact_vector_search(encoded.vector, model, encoded.query.filters, limit=50)
        elapsed_ms = (time.perf_counter() - command_started) * 1000
        exact_ids[encoded.query.query_id] = tuple(_unique_ids(hits)[:20])
        for _ in range(repetitions):
            started = time.perf_counter()
            db.exact_vector_search(encoded.vector, model, encoded.query.filters, limit=50)
            exact_timings.append((time.perf_counter() - started) * 1000)
        # Keep the first measured timing after warm-up elsewhere; all runs are reported.
        del elapsed_ms

    exact_plan = db.explain_vector(
        encoded_queries[0].vector,
        model,
        encoded_queries[0].query.filters,
        query_id=encoded_queries[0].query.query_id,
    )
    baseline = {
        "config": "exact_cosine_no_hnsw",
        "count": len(encoded_queries),
        "repetitions": repetitions,
        "latency_ms": latency_summary(exact_timings),
        "neighbor_recall_at_20_vs_exact": 1.0,
        "fallback_count": 0,
        "plan": {
            "query_id": exact_plan.query_id,
            "used_indexes": list(exact_plan.used_indexes),
            "seq_scan_nodes": exact_plan.seq_scan_nodes,
        },
    }
    return [baseline], {
        **exact_ids,
        "__timings__": exact_timings,
    }


def benchmark_hnsw(
    db: RetrievalDatabase,
    model: ModelRegistration,
    encoded_queries: list[EncodedQuery],
    exact_state: dict[str, Any],
    *,
    ef_values: tuple[int, ...] = (40, 100, 200),
    repetitions: int = 3,
) -> list[dict[str, Any]]:
    exact_ids = {key: value for key, value in exact_state.items() if key != "__timings__"}
    configs = [
        ("hnsw_iterative_forced_ef40", 40, True, True, 40),
        ("hnsw_iterative_forced_ef100", 100, True, True, 100),
        ("hnsw_iterative_forced_ef200", 200, True, True, 200),
        ("hnsw_non_iterative_forced_ef100", 100, True, False, 100),
        ("hnsw_iterative_natural_ef40", 40, False, True, 40),
    ]
    results: list[dict[str, Any]] = []
    for name, ef_search, force_index, iterative_scan, required_ef in configs:
        if required_ef not in ef_values and force_index:
            continue
        timings: list[float] = []
        final_recalls: list[float] = []
        index_only_recalls: list[float] = []
        unfiltered_final: list[float] = []
        unfiltered_index: list[float] = []
        filtered_final: list[float] = []
        filtered_index: list[float] = []
        fallbacks = 0
        observed_ef: set[int] = set()
        observed_scan: set[str] = set()
        for encoded in encoded_queries:
            for _ in range(repetitions):
                started = time.perf_counter()
                outcome = db.hnsw_vector_search(
                    encoded.vector,
                    model,
                    encoded.query.filters,
                    limit=50,
                    ef_search=ef_search,
                    force_index=force_index,
                    iterative_scan=iterative_scan,
                )
                timings.append((time.perf_counter() - started) * 1000)
                if outcome.used_exact_fallback:
                    fallbacks += 1
            observed_ef.add(outcome.effective_ef_search)
            observed_scan.add(outcome.iterative_scan)
            final_ids = set(_unique_ids(list(outcome.hits))[:20])
            index_only_ids = set(_unique_ids(list(outcome.approximate_hits))[:20])
            baseline_ids = set(exact_ids[encoded.query.query_id])
            final_score = len(final_ids & baseline_ids) / 20.0
            index_score = len(index_only_ids & baseline_ids) / 20.0
            final_recalls.append(final_score)
            index_only_recalls.append(index_score)
            if encoded.query.filters != QueryFilter():
                filtered_final.append(final_score)
                filtered_index.append(index_score)
            else:
                unfiltered_final.append(final_score)
                unfiltered_index.append(index_score)
        plan = db.explain_vector(
            encoded_queries[0].vector,
            model,
            encoded_queries[0].query.filters,
            ef_search=ef_search,
            force_index=force_index,
            iterative_scan=iterative_scan,
            query_id=encoded_queries[0].query.query_id,
        )
        results.append(
            {
                "config": name,
                "ef_search": ef_search,
                "force_index": force_index,
                "iterative_scan_requested": iterative_scan,
                "observed_ef_search": sorted(observed_ef),
                "observed_iterative_scan": sorted(observed_scan),
                "count": len(encoded_queries),
                "repetitions": repetitions,
                "latency_ms": latency_summary(timings),
                "with_exact_fallback_recall_at_20": round(statistics.fmean(final_recalls), 6),
                "index_only_recall_at_20": round(statistics.fmean(index_only_recalls), 6),
                "unfiltered_with_exact_fallback_recall_at_20": _mean_or_zero(unfiltered_final),
                "unfiltered_index_only_recall_at_20": _mean_or_zero(unfiltered_index),
                "filtered_with_exact_fallback_recall_at_20": _mean_or_zero(filtered_final),
                "filtered_index_only_recall_at_20": _mean_or_zero(filtered_index),
                "fallback_count": fallbacks,
                "plan": {
                    "query_id": plan.query_id,
                    "used_indexes": list(plan.used_indexes),
                    "seq_scan_nodes": plan.seq_scan_nodes,
                },
            }
        )
    return results


def _mean_or_zero(values: list[float]) -> float:
    return round(statistics.fmean(values), 6) if values else 0.0


def environment_snapshot(
    identity: ModelIdentity,
    db_info: dict[str, object],
    *,
    threads: int,
) -> dict[str, object]:
    process = psutil.Process()
    packages = {}
    for package in (
        "huggingface-hub",
        "jieba",
        "numpy",
        "pgvector",
        "psutil",
        "psycopg",
        "torch",
        "transformers",
    ):
        try:
            packages[package] = version(package)
        except PackageNotFoundError:
            packages[package] = "NOT_INSTALLED"
    return {
        "schema": "finintel.poc06.environment.v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "logical_cpu_count": psutil.cpu_count(logical=True),
        "physical_cpu_count": psutil.cpu_count(logical=False),
        "memory_total_bytes": int(psutil.virtual_memory().total),
        "python": platform.python_version(),
        "packages": packages,
        "torch_threads": threads,
        "process_rss_bytes": int(process.memory_info().rss),
        "process_peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
        "model": identity.to_dict(),
        "database": db_info,
        "network_or_paid_calls": 0,
    }


def write_evidence(
    output_dir: Path,
    *,
    summary: Mapping[str, object],
    environment: Mapping[str, object],
    retrieval: Mapping[str, object],
    benchmark: Mapping[str, object],
    manifest: Mapping[str, object],
) -> dict[str, str]:
    output_dir.mkdir(parents=True, exist_ok=True)
    documents: dict[str, Mapping[str, object]] = {
        "summary.json": summary,
        "environment.json": environment,
        "retrieval-eval.json": retrieval,
        "vector-benchmark.json": benchmark,
        "dataset-manifest.json": manifest,
    }
    hashes: dict[str, str] = {}
    for name, payload in documents.items():
        encoded = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True).encode() + b"\n"
        (output_dir / name).write_bytes(encoded)
        hashes[name] = hashlib.sha256(encoded).hexdigest()
    manifest_lines = [f"{hashes[name]}  {name}" for name in sorted(hashes)]
    (output_dir / "MANIFEST.sha256").write_text("\n".join(manifest_lines) + "\n")
    return hashes
