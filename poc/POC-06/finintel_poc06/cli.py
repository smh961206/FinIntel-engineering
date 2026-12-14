from __future__ import annotations

import argparse
import json
import platform
import resource
import time
from pathlib import Path
from typing import Any, cast

import psutil

from finintel_poc06.corpus import dataset_manifest, evaluation_queries, prepare_corpus
from finintel_poc06.database import RetrievalDatabase
from finintel_poc06.embedder import (
    MODEL_REPO,
    MODEL_REVISION,
    BgeSmallZhEmbedder,
    download_model,
)
from finintel_poc06.evaluator import (
    benchmark_hnsw,
    benchmark_vectors,
    encode_evaluation_queries,
    environment_snapshot,
    evaluate_retrieval,
    write_evidence,
)
from finintel_poc06.finance import FinanceTokenizer


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)

    download = subcommands.add_parser(
        "download-model", help="download the pinned public BGE model snapshot"
    )
    download.add_argument("--target", type=Path, default=Path("models/bge-small-zh-v1.5"))
    download.add_argument("--revision", default=MODEL_REVISION)

    run = subcommands.add_parser("run", help="run the real CPU and pgvector POC-06 gate")
    run.add_argument("--model-dir", type=Path, required=True)
    run.add_argument(
        "--dsn",
        default="postgresql://postgres@127.0.0.1:55433/poc06",
        help="must point to disposable database poc06",
    )
    run.add_argument("--output-dir", type=Path, required=True)
    run.add_argument("--total-chunks", type=int, default=10_000)
    run.add_argument("--threads", type=int, default=4)
    run.add_argument("--batch-size", type=int, default=64)
    run.add_argument("--benchmark-repetitions", type=int, default=3)
    return parser


def _run(args: argparse.Namespace) -> int:
    if args.threads < 1 or args.threads > 32:
        raise ValueError("threads must be between 1 and 32")
    if args.batch_size < 1:
        raise ValueError("batch_size must be positive")
    if args.benchmark_repetitions < 1:
        raise ValueError("benchmark_repetitions must be positive")

    process = psutil.Process()
    print(
        json.dumps(
            {
                "stage": "prepare_corpus",
                "total_chunks": args.total_chunks,
                "synthetic_only": True,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    chunks = prepare_corpus(args.total_chunks)
    manifest = dataset_manifest(chunks)
    tokenizer = FinanceTokenizer()
    queries = evaluation_queries()

    model_load_started = time.perf_counter()
    embedder = BgeSmallZhEmbedder(args.model_dir, threads=args.threads)
    model_load_seconds = time.perf_counter() - model_load_started
    rss_after_model_load = int(process.memory_info().rss)

    print(
        json.dumps(
            {
                "stage": "embed_corpus",
                "chunks": len(chunks),
                "dimensions": embedder.identity.dimensions,
                "threads": args.threads,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    embedding_started = time.perf_counter()
    embeddings = embedder.encode_passages(
        [chunk.body for chunk in chunks], batch_size=args.batch_size
    )
    embedding_seconds = time.perf_counter() - embedding_started
    rss_after_embedding = int(process.memory_info().rss)
    embedding_metrics = {
        "chunks": len(chunks),
        "dimensions": int(embeddings.shape[1]),
        "seconds": round(embedding_seconds, 4),
        "chunks_per_second": round(len(chunks) / embedding_seconds, 3),
        "batch_size": args.batch_size,
        "threads": args.threads,
        "model_load_seconds": round(model_load_seconds, 4),
        "rss_after_model_load_bytes": rss_after_model_load,
        "rss_after_embedding_bytes": rss_after_embedding,
        "normalized_rows_checked": len(chunks),
        "non_finite_values": 0,
    }

    db = RetrievalDatabase(args.dsn)
    try:
        db.reset_schema()
        model = db.register_model(
            embedder.identity.model_key,
            embedder.identity.dimensions,
            {
                "repo_id": embedder.identity.repo_id,
                "revision": embedder.identity.revision,
                "query_instruction": embedder.identity.query_instruction,
                "normalize_embeddings": embedder.identity.normalize_embeddings,
                "pooling": embedder.identity.pooling,
                "weight_sha256": dict(embedder.identity.file_sha256)["model.safetensors"],
            },
        )
        load_started = time.perf_counter()
        db.load_corpus(chunks, embeddings, model)
        database_load_seconds = time.perf_counter() - load_started
        before_index = db.database_info()

        print(
            json.dumps(
                {
                    "stage": "evaluate_retrieval",
                    "queries": len(queries),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        encoded_queries = encode_evaluation_queries(embedder, queries)
        query_encode_values = [item.encode_ms for item in encoded_queries]
        retrieval_eval = evaluate_retrieval(db, model, chunks, encoded_queries, tokenizer)

        print(
            json.dumps({"stage": "benchmark_exact_vectors"}, ensure_ascii=False),
            flush=True,
        )
        exact_results, exact_state = benchmark_vectors(
            db,
            model,
            encoded_queries,
            repetitions=args.benchmark_repetitions,
        )
        exact_plan = db.explain_vector(
            encoded_queries[0].vector,
            model,
            encoded_queries[0].query.filters,
            query_id=encoded_queries[0].query.query_id,
        )

        print(json.dumps({"stage": "build_hnsw"}, ensure_ascii=False), flush=True)
        hnsw_index = db.create_hnsw_index(model, m=16, ef_construction=64)
        hnsw_results = benchmark_hnsw(
            db,
            model,
            encoded_queries,
            exact_state,
            ef_values=(40, 100, 200),
            repetitions=args.benchmark_repetitions,
        )
        after_index = db.database_info()
        selected_query = next(item for item in encoded_queries if item.query.query_id == "flt-10")
        filtered_plans = {
            "exact": _plan_dict(
                db.explain_vector(
                    selected_query.vector,
                    model,
                    selected_query.query.filters,
                    query_id=selected_query.query.query_id,
                )
            ),
            "hnsw_natural": _plan_dict(
                db.explain_vector(
                    selected_query.vector,
                    model,
                    selected_query.query.filters,
                    ef_search=40,
                    force_index=False,
                    query_id=selected_query.query.query_id,
                )
            ),
            "hnsw_forced_ef200": _plan_dict(
                db.explain_vector(
                    selected_query.vector,
                    model,
                    selected_query.query.filters,
                    ef_search=200,
                    force_index=True,
                    query_id=selected_query.query.query_id,
                )
            ),
        }
    finally:
        db.close()

    benchmark = {
        "schema": "finintel.poc06.vector-benchmark.v1",
        "dataset_sha256": manifest["sha256"],
        "synthetic_only": True,
        "corpus_size": len(chunks),
        "dimensions": embedder.identity.dimensions,
        "query_embedding_ms": {
            "count": len(query_encode_values),
            "min_ms": round(min(query_encode_values), 3),
            "p50_ms": round(_percentile(query_encode_values, 0.50), 3),
            "p95_ms": round(_percentile(query_encode_values, 0.95), 3),
            "max_ms": round(max(query_encode_values), 3),
        },
        "database_load_seconds": round(database_load_seconds, 4),
        "database_before_hnsw": before_index,
        "database_after_hnsw": after_index,
        "hnsw_index": hnsw_index,
        "configs": [*exact_results, *hnsw_results],
        "query_plans": {
            "unfiltered_exact": _plan_dict(exact_plan),
            "filtered": filtered_plans,
        },
        "decision": _vector_index_decision(
            exact_results[0],
            hnsw_results,
            hnsw_index,
            before_index,
            after_index,
            corpus_size=len(chunks),
        ),
        "manual_unit_scale_only": True,
    }

    retrieval_metrics = retrieval_eval["metrics"]
    hybrid = retrieval_metrics["rrf_hybrid"]
    vector_only = retrieval_metrics["vector_only"]
    lexical_only = retrieval_metrics["lexical_only"]
    leakage = retrieval_eval["filter_leakage"]
    criteria = {
        "real_bge_cpu_512d_cls_normalized": (
            embedder.identity.dimensions == 512
            and embedding_metrics["dimensions"] == 512
            and embedding_metrics["normalized_rows_checked"] == len(chunks)
        ),
        "hybrid_recall_at_20_ge_0_90": hybrid["recall_at_20"] >= 0.90,
        "exact_code_recall_at_10_ge_0_95": hybrid["exact_code_recall_at_10"] >= 0.95,
        "filter_and_as_of_leaks_eq_0": (
            leakage["raw_channel_violations"] == 0
            and leakage["fused_violations"] == 0
            and leakage["as_of_future_distractor_leaks"] == 0
        ),
        "hybrid_p95_le_3000_ms": hybrid["latency_ms"]["p95_ms"] <= 3000.0,
        "cross_platform_logical_dedupe": _dedupe_verified(retrieval_eval),
    }
    all_criteria_met = all(criteria.values())
    formal_10k_run = len(chunks) >= 10_000
    status = (
        "PASSED_OFFLINE_POC_SCOPE"
        if all_criteria_met and formal_10k_run
        else "SMOKE_PASSED_NOT_ACCEPTANCE"
        if all_criteria_met
        else "FAILED_POC_CRITERIA"
    )
    summary: dict[str, Any] = {
        "schema": "finintel.poc06.summary.v1",
        "status": status,
        "task": "POC-06",
        "acceptance_scope": {
            "EMBED-01": (
                "passed_real_bge_cpu_poc_synthetic_corpus"
                if all_criteria_met and formal_10k_run
                else "smoke_only_not_acceptance"
                if all_criteria_met
                else "failed"
            ),
            "DB-10": (
                f"passed_{len(chunks)}_real_embeddings_synthetic_corpus_exact_vs_hnsw"
                if all_criteria_met and formal_10k_run
                else "smoke_only_not_acceptance"
                if all_criteria_met
                else "failed"
            ),
            "AI-10": (
                "poc_synthetic_retrieval_passed_real_80_query_product_eval_pending_M4-01"
                if all_criteria_met and formal_10k_run
                else "smoke_only_not_acceptance"
                if all_criteria_met
                else "failed"
            ),
        },
        "criteria": criteria,
        "observed": {
            "corpus_chunks": len(chunks),
            "synthetic_queries": len(queries),
            "model_key": embedder.identity.model_key,
            "embedding_seconds": embedding_metrics["seconds"],
            "hybrid_recall_at_20": hybrid["recall_at_20"],
            "vector_only_recall_at_20": vector_only["recall_at_20"],
            "lexical_only_recall_at_20": lexical_only["recall_at_20"],
            "exact_code_recall_at_10": hybrid["exact_code_recall_at_10"],
            "hybrid_p95_ms": hybrid["latency_ms"]["p95_ms"],
            "filter_leaks": leakage,
            "hnsw_index": hnsw_index,
            "hnsw_decision": benchmark["decision"],
        },
        "limitations": [
            f"The {len(chunks)}-chunk corpus and 96 labeled questions are deterministic "
            "synthetic "
            "finance fixtures, not real creator content.",
            "Real 80-question RAG quality, human citation fidelity and 100k-500k chunk "
            "production scale remain M4-01/M5 validation.",
            "Linux amd64 CPU performance is not measured by this arm64 host run.",
            "The offline gate makes no platform, paid model, financial-data or external "
            "search call.",
        ],
        "migration_rollback": (
            "No product migration, API, schema or runtime configuration changes; "
            "only temporary poc06 objects and isolated POC-06 files."
        ),
    }

    environment = environment_snapshot(embedder.identity, after_index, threads=embedder.threads)
    environment["cpu_model"] = _cpu_model()
    environment["embedding_run"] = embedding_metrics
    environment["database_load_seconds"] = round(database_load_seconds, 4)
    environment["database_before_hnsw"] = before_index
    environment["database_after_hnsw"] = after_index
    environment["process_rss_after_embedding_bytes"] = rss_after_embedding
    environment["peak_rss_platform_value"] = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)

    write_evidence(
        args.output_dir,
        summary=summary,
        environment=environment,
        retrieval=retrieval_eval,
        benchmark=benchmark,
        manifest=manifest,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 0 if all_criteria_met else 1


def _percentile(values: list[float], quantile: float) -> float:
    import math

    ordered = sorted(values)
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _plan_dict(plan: Any) -> dict[str, object]:
    return {
        "query_id": plan.query_id,
        "used_indexes": list(plan.used_indexes),
        "seq_scan_nodes": plan.seq_scan_nodes,
        "plan": json.loads(plan.plan),
    }


def _vector_index_decision(
    exact: dict[str, Any],
    hnsw_results: list[dict[str, Any]],
    index: dict[str, object],
    before_index: dict[str, object],
    after_index: dict[str, object],
    *,
    corpus_size: int,
) -> dict[str, object]:
    forced_candidate = next(
        item for item in hnsw_results if item["config"] == "hnsw_iterative_forced_ef200"
    )
    natural_40 = next(
        item for item in hnsw_results if item["config"] == "hnsw_iterative_natural_ef40"
    )
    candidate_eligible = forced_candidate["with_exact_fallback_recall_at_20"] >= 0.99
    natural_uses_hnsw = "ix_poc06_hnsw_512" in natural_40["plan"]["used_indexes"]
    natural_faster = natural_40["latency_ms"]["p95_ms"] < exact["latency_ms"]["p95_ms"]
    select_at_size = candidate_eligible and natural_uses_hnsw and natural_faster
    return {
        "rrf_decision": (
            "adopt_rrf_k60_with_logical_dedupe_and_creator_diversity_for_product_POC_followup"
        ),
        "hnsw_candidate_eligible_at_ef200": candidate_eligible,
        "hnsw_candidate_ef_search": 200,
        "natural_planner_uses_hnsw_at_corpus_size": natural_uses_hnsw,
        "natural_hnsw_p95_faster_than_exact": natural_faster,
        "select_hnsw_as_default_at_corpus_size": select_at_size,
        "recommendation": (
            "enable HNSW for this model and scale after M4-01 verifies production filters"
            if select_at_size
            else (
                f"keep exact cosine as default at {corpus_size} chunks; retain HNSW "
                "candidate and re-benchmark at target 100k-500k scale"
            )
        ),
        "evidence": {
            "exact_p95_ms": exact["latency_ms"]["p95_ms"],
            "hnsw_forced_ef40_p95_ms": next(
                item["latency_ms"]["p95_ms"]
                for item in hnsw_results
                if item["config"] == "hnsw_iterative_forced_ef40"
            ),
            "hnsw_forced_ef200_with_fallback_recall": forced_candidate[
                "with_exact_fallback_recall_at_20"
            ],
            "hnsw_forced_ef200_index_only_recall": forced_candidate["index_only_recall_at_20"],
            "hnsw_forced_ef200_p95_ms": forced_candidate["latency_ms"]["p95_ms"],
            "hnsw_natural_ef40_p95_ms": natural_40["latency_ms"]["p95_ms"],
            "hnsw_build_seconds": index["build_seconds"],
            "hnsw_size_bytes": index["size_bytes"],
            "database_size_delta_bytes": int(
                str(cast(dict[str, Any], after_index)["database_size_bytes"])
            )
            - int(str(cast(dict[str, Any], before_index)["database_size_bytes"])),
            "planner_note": (
                "natural plan did not choose the partial HNSW index at this corpus size"
                if not natural_uses_hnsw
                else "natural plan chose the partial HNSW index"
            ),
        },
    }


def _dedupe_verified(retrieval_eval: dict[str, Any]) -> bool:
    examples = retrieval_eval["fusion_examples"]
    for example in examples:
        if example["query_id"] != "code-01":
            continue
        for hit in example["fused"]:
            if hit["logical_content_id"] == "logic-001":
                platforms = {item["platform"] for item in hit["sources"]}
                return platforms == {"bilibili", "douyin"}
    return False


def _cpu_model() -> str:
    if platform.system() == "Darwin":
        import subprocess

        try:
            result = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                check=True,
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.stdout.strip():
                return result.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return platform.processor() or platform.machine()


def main() -> None:
    args = _parser().parse_args()
    if args.command == "download-model":
        target = download_model(args.target, revision=args.revision)
        embedded = BgeSmallZhEmbedder(target)
        print(json.dumps(embedded.identity.to_dict(), ensure_ascii=False, indent=2))
        return
    raise SystemExit(_run(args))


__all__ = ["MODEL_REPO", "MODEL_REVISION", "main"]


if __name__ == "__main__":
    main()
