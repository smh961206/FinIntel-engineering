from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, cast

import numpy as np
import psycopg
from numpy.typing import NDArray
from pgvector.psycopg import register_vector
from psycopg.types.json import Jsonb

from finintel_poc06.finance import build_tsquery
from finintel_poc06.models import ChunkRecord, QueryFilter, QueryPlan, RankedHit

_CHANNEL_SELECT = """
    c.chunk_id,
    c.logical_content_id,
    c.source_content_id,
    c.creator,
    c.platform,
    c.body
"""
_EMPTY_FILTER = QueryFilter()


@dataclass(frozen=True, slots=True)
class VectorSearchResult:
    hits: tuple[RankedHit, ...]
    approximate_hits: tuple[RankedHit, ...]
    used_exact_fallback: bool
    effective_ef_search: int
    iterative_scan: str


@dataclass(frozen=True, slots=True)
class ModelRegistration:
    model_id: uuid.UUID
    model_key: str
    dimensions: int
    config: dict[str, object]


class RetrievalDatabase:
    """Disposable PostgreSQL 17/pgvector database for POC-06."""

    def __init__(self, dsn: str) -> None:
        self.connection = psycopg.connect(dsn, autocommit=False)
        database = self.connection.execute("SELECT current_database()").fetchone()
        if database is None or database[0] != "poc06":
            self.connection.close()
            raise ValueError("POC-06 refuses to modify a database other than poc06")
        version_num = int(
            self.connection.execute("SHOW server_version_num").fetchone()[0]  # type: ignore[index]
        )
        if version_num < 170000:
            self.connection.close()
            raise ValueError(f"PostgreSQL 17 required, got server_version_num={version_num}")
        self.connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
        self.connection.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        self.connection.commit()
        self.connection.rollback()
        register_vector(self.connection)

    def close(self) -> None:
        self.connection.close()

    def reset_schema(self) -> None:
        self.connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
        self.connection.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        self.connection.execute("DROP SCHEMA IF EXISTS poc06 CASCADE")
        self.connection.execute("CREATE SCHEMA poc06")
        self.connection.execute(
            """
            CREATE TABLE poc06.chunks (
                chunk_id text PRIMARY KEY,
                logical_content_id text NOT NULL,
                source_content_id text NOT NULL,
                creator text NOT NULL,
                platform text NOT NULL CHECK (platform IN ('bilibili', 'douyin')),
                published_at timestamptz NOT NULL,
                available_at timestamptz NOT NULL,
                body text NOT NULL,
                segmented_text text NOT NULL,
                exact_tokens text[] NOT NULL,
                search_vector tsvector GENERATED ALWAYS AS
                    (to_tsvector('simple'::regconfig, segmented_text)) STORED
            );
            CREATE INDEX ix_poc06_chunks_creator_time
                ON poc06.chunks (creator, published_at, available_at);
            CREATE INDEX ix_poc06_chunks_platform_time
                ON poc06.chunks (platform, published_at, available_at);
            CREATE INDEX ix_poc06_chunks_search_vector
                ON poc06.chunks USING gin (search_vector);
            CREATE INDEX ix_poc06_chunks_body_trgm
                ON poc06.chunks USING gin (body gin_trgm_ops);
            CREATE INDEX ix_poc06_chunks_exact_tokens
                ON poc06.chunks USING gin (exact_tokens);

            CREATE TABLE poc06.embedding_models (
                id uuid PRIMARY KEY,
                model_key text NOT NULL UNIQUE,
                dimensions integer NOT NULL CHECK (dimensions > 0),
                config jsonb NOT NULL,
                UNIQUE (id, dimensions)
            );
            CREATE TABLE poc06.embeddings (
                chunk_id text NOT NULL REFERENCES poc06.chunks(chunk_id) ON DELETE CASCADE,
                model_id uuid NOT NULL,
                dimensions integer NOT NULL,
                embedding vector NOT NULL,
                PRIMARY KEY (chunk_id, model_id),
                FOREIGN KEY (model_id, dimensions)
                    REFERENCES poc06.embedding_models(id, dimensions),
                CHECK (vector_dims(embedding) = dimensions)
            );
            CREATE INDEX ix_poc06_embeddings_model
                ON poc06.embeddings (model_id);
            """
        )
        self.connection.commit()

    def register_model(
        self,
        model_key: str,
        dimensions: int,
        config: dict[str, object],
    ) -> ModelRegistration:
        model_id = uuid.uuid5(uuid.NAMESPACE_URL, f"finintel-poc06:{model_key}")
        self.connection.execute(
            """
            INSERT INTO poc06.embedding_models (id, model_key, dimensions, config)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (model_key) DO NOTHING
            """,
            (model_id, model_key, dimensions, Jsonb(config)),
        )
        stored = self.connection.execute(
            """
            SELECT id, dimensions, config FROM poc06.embedding_models WHERE model_key = %s
            """,
            (model_key,),
        ).fetchone()
        if stored is None or stored[1] != dimensions:
            raise ValueError("stored model identity does not match requested dimensions")
        self.connection.commit()
        return ModelRegistration(
            model_id=stored[0],
            model_key=model_key,
            dimensions=stored[1],
            config=dict(stored[2]),
        )

    def load_corpus(
        self,
        chunks: tuple[ChunkRecord, ...],
        embeddings: NDArray[np.float32],
        model: ModelRegistration,
    ) -> None:
        if embeddings.shape != (len(chunks), model.dimensions):
            raise ValueError(
                f"embedding shape {embeddings.shape} does not match "
                f"({len(chunks)}, {model.dimensions})"
            )
        with self.connection.cursor() as cursor:
            with cursor.copy(
                """
                COPY poc06.chunks (
                    chunk_id, logical_content_id, source_content_id, creator, platform,
                    published_at, available_at, body, segmented_text, exact_tokens
                ) FROM STDIN
                """
            ) as copy:
                for chunk in chunks:
                    copy.write_row(
                        (
                            chunk.chunk_id,
                            chunk.logical_content_id,
                            chunk.source_content_id,
                            chunk.creator,
                            chunk.platform,
                            chunk.published_at,
                            chunk.available_at,
                            chunk.body,
                            chunk.segmented_text,
                            list(chunk.exact_tokens),
                        )
                    )
            with cursor.copy(
                """
                COPY poc06.embeddings (chunk_id, model_id, dimensions, embedding)
                FROM STDIN
                """
            ) as copy:
                for chunk, vector in zip(chunks, embeddings, strict=True):
                    copy.write_row(
                        (
                            chunk.chunk_id,
                            model.model_id,
                            model.dimensions,
                            vector.astype(np.float32, copy=False),
                        )
                    )
        self.connection.commit()

    def insert_single_embedding(
        self,
        chunk_id: str,
        model: ModelRegistration,
        vector: NDArray[np.float32],
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO poc06.embeddings (chunk_id, model_id, dimensions, embedding)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (chunk_id, model_id) DO UPDATE SET embedding = EXCLUDED.embedding
            """,
            (chunk_id, model.model_id, model.dimensions, vector.astype(np.float32, copy=False)),
        )
        self.connection.commit()

    @staticmethod
    def _filter_fragments(
        query_filter: QueryFilter,
        model: ModelRegistration,
        *,
        literal_model: bool,
    ) -> tuple[list[str], list[object]]:
        fragments = ["e.dimensions = %s"]
        params: list[object] = [model.dimensions]
        if literal_model:
            fragments.insert(0, f"e.model_id = '{model.model_id}'::uuid")
        else:
            fragments.insert(0, "e.model_id = %s")
            params.insert(0, model.model_id)
        if query_filter.creators:
            fragments.append("c.creator = ANY(%s)")
            params.append(list(query_filter.creators))
        if query_filter.platforms:
            fragments.append("c.platform = ANY(%s)")
            params.append(list(query_filter.platforms))
        if query_filter.published_from is not None:
            fragments.append("c.published_at >= %s")
            params.append(query_filter.published_from)
        if query_filter.published_to is not None:
            fragments.append("c.published_at <= %s")
            params.append(query_filter.published_to)
        if query_filter.as_of is not None:
            fragments.append("c.available_at <= %s")
            params.append(query_filter.as_of)
        return fragments, params

    def exact_vector_search(
        self,
        vector: NDArray[np.float32],
        model: ModelRegistration,
        query_filter: QueryFilter = _EMPTY_FILTER,
        *,
        limit: int = 50,
    ) -> list[RankedHit]:
        fragments, filter_params = self._filter_fragments(query_filter, model, literal_model=False)
        sql = f"""
            SELECT {_CHANNEL_SELECT},
                   1 - (e.embedding::vector({model.dimensions}) <=>
                        %s::vector({model.dimensions})) AS score
            FROM poc06.embeddings e
            JOIN poc06.chunks c ON c.chunk_id = e.chunk_id
            WHERE {" AND ".join(fragments)}
            ORDER BY e.embedding::vector({model.dimensions}) <=>
                     %s::vector({model.dimensions}), c.chunk_id
            LIMIT %s
        """
        params: list[object] = [vector.astype(np.float32, copy=False), *filter_params]
        params.append(vector.astype(np.float32, copy=False))
        params.append(limit)
        rows = self.connection.execute(sql, params).fetchall()
        self.connection.commit()
        return [_hit(row, "vector_exact") for row in rows]

    def create_hnsw_index(
        self,
        model: ModelRegistration,
        *,
        m: int = 16,
        ef_construction: int = 64,
    ) -> dict[str, object]:
        index_name = f"ix_poc06_hnsw_{model.dimensions}"
        started = time.perf_counter()
        self.connection.execute(
            f"""
            CREATE INDEX {index_name}
            ON poc06.embeddings
            USING hnsw ((embedding::vector({model.dimensions})) vector_cosine_ops)
            WITH (m = {int(m)}, ef_construction = {int(ef_construction)})
            WHERE model_id = '{model.model_id}'::uuid
            """
        )
        self.connection.commit()
        elapsed = time.perf_counter() - started
        size = self.connection.execute(
            "SELECT pg_relation_size(%s)", (f"poc06.{index_name}",)
        ).fetchone()
        self.connection.commit()
        return {
            "name": index_name,
            "m": m,
            "ef_construction": ef_construction,
            "build_seconds": round(elapsed, 4),
            "size_bytes": int(size[0]) if size else 0,
            "filter": f"model_id = '{model.model_id}'::uuid",
            "expression": f"(embedding::vector({model.dimensions})) vector_cosine_ops",
        }

    def hnsw_vector_search(
        self,
        vector: NDArray[np.float32],
        model: ModelRegistration,
        query_filter: QueryFilter = _EMPTY_FILTER,
        *,
        limit: int = 50,
        ef_search: int = 40,
        force_index: bool = False,
        iterative_scan: bool = True,
    ) -> VectorSearchResult:
        fragments, filter_params = self._filter_fragments(query_filter, model, literal_model=True)
        sql = f"""
            SELECT {_CHANNEL_SELECT},
                   1 - (e.embedding::vector({model.dimensions}) <=>
                        %s::vector({model.dimensions})) AS score
            FROM poc06.embeddings e
            JOIN poc06.chunks c ON c.chunk_id = e.chunk_id
            WHERE {" AND ".join(fragments)}
            ORDER BY e.embedding::vector({model.dimensions}) <=>
                     %s::vector({model.dimensions}), c.chunk_id
            LIMIT %s
        """
        with self.connection.transaction():
            scan_mode = "relaxed_order" if iterative_scan else "off"
            self.connection.execute(f"SET LOCAL hnsw.iterative_scan = {scan_mode}")
            self.connection.execute(f"SET LOCAL hnsw.ef_search = {int(ef_search)}")
            if force_index:
                self.connection.execute("SET LOCAL enable_seqscan = off")
            params: list[object] = [vector.astype(np.float32, copy=False), *filter_params]
            params.extend((vector.astype(np.float32, copy=False), limit))
            rows = self.connection.execute(sql, params).fetchall()
            effective_ef = int(
                self.connection.execute("SHOW hnsw.ef_search").fetchone()[0]  # type: ignore[index]
            )
            observed_scan_mode = str(
                self.connection.execute("SHOW hnsw.iterative_scan").fetchone()[0]  # type: ignore[index]
            )
        hits = [_hit(row, "vector_hnsw") for row in rows]
        if len(hits) >= limit:
            return VectorSearchResult(
                tuple(hits),
                approximate_hits=tuple(hits),
                used_exact_fallback=False,
                effective_ef_search=effective_ef,
                iterative_scan=observed_scan_mode,
            )
        exact = self.exact_vector_search(vector, model, query_filter, limit=limit)
        return VectorSearchResult(
            tuple(exact),
            approximate_hits=tuple(hits),
            used_exact_fallback=True,
            effective_ef_search=effective_ef,
            iterative_scan=observed_scan_mode,
        )

    def lexical_search(
        self,
        tokens: list[str],
        model: ModelRegistration,
        query_filter: QueryFilter = _EMPTY_FILTER,
        *,
        limit: int = 50,
    ) -> list[RankedHit]:
        tsquery = build_tsquery(tokens)
        if not tsquery:
            return []
        fragments, filter_params = self._filter_fragments(query_filter, model, literal_model=False)
        sql = f"""
            SELECT {_CHANNEL_SELECT},
                   ts_rank_cd(
                       c.search_vector,
                       to_tsquery('simple', %s)
                   ) AS score
            FROM poc06.embeddings e
            JOIN poc06.chunks c ON c.chunk_id = e.chunk_id
            WHERE c.search_vector @@ to_tsquery('simple', %s)
              AND {" AND ".join(fragments)}
            ORDER BY score DESC, c.chunk_id
            LIMIT %s
        """
        rows = self.connection.execute(sql, [tsquery, tsquery, *filter_params, limit]).fetchall()
        self.connection.commit()
        return [_hit(row, "lexical_fts") for row in rows]

    def trigram_search(
        self,
        query_text: str,
        model: ModelRegistration,
        query_filter: QueryFilter = _EMPTY_FILTER,
        *,
        limit: int = 50,
    ) -> list[RankedHit]:
        fragments, filter_params = self._filter_fragments(query_filter, model, literal_model=False)
        sql = f"""
            SELECT {_CHANNEL_SELECT},
                   word_similarity(%s, c.body) AS score
            FROM poc06.embeddings e
            JOIN poc06.chunks c ON c.chunk_id = e.chunk_id
            WHERE word_similarity(%s, c.body) > 0
              AND {" AND ".join(fragments)}
            ORDER BY score DESC, c.chunk_id
            LIMIT %s
        """
        rows = self.connection.execute(
            sql, [query_text, query_text, *filter_params, limit]
        ).fetchall()
        self.connection.commit()
        return [_hit(row, "pg_trgm") for row in rows]

    def exact_token_search(
        self,
        exact_tokens: list[str],
        model: ModelRegistration,
        query_filter: QueryFilter = _EMPTY_FILTER,
        *,
        limit: int = 50,
    ) -> list[RankedHit]:
        if not exact_tokens:
            return []
        fragments, filter_params = self._filter_fragments(query_filter, model, literal_model=False)
        sql = f"""
            SELECT {_CHANNEL_SELECT},
                   (
                       SELECT count(*)::double precision
                       FROM unnest(c.exact_tokens) AS token
                       WHERE token = ANY(%s::text[])
                   ) AS score
            FROM poc06.embeddings e
            JOIN poc06.chunks c ON c.chunk_id = e.chunk_id
            WHERE c.exact_tokens && %s::text[]
              AND {" AND ".join(fragments)}
            ORDER BY score DESC, c.chunk_id
            LIMIT %s
        """
        rows = self.connection.execute(
            sql, [exact_tokens, exact_tokens, *filter_params, limit]
        ).fetchall()
        self.connection.commit()
        return [_hit(row, "exact_token") for row in rows]

    def explain_vector(
        self,
        vector: NDArray[np.float32],
        model: ModelRegistration,
        query_filter: QueryFilter,
        *,
        ef_search: int = 40,
        force_index: bool = False,
        iterative_scan: bool = True,
        query_id: str = "plan",
    ) -> QueryPlan:
        fragments, filter_params = self._filter_fragments(query_filter, model, literal_model=True)
        sql = f"""
            EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
            SELECT {_CHANNEL_SELECT},
                   1 - (e.embedding::vector({model.dimensions}) <=>
                        %s::vector({model.dimensions})) AS score
            FROM poc06.embeddings e
            JOIN poc06.chunks c ON c.chunk_id = e.chunk_id
            WHERE {" AND ".join(fragments)}
            ORDER BY e.embedding::vector({model.dimensions}) <=>
                     %s::vector({model.dimensions}), c.chunk_id
            LIMIT 20
        """
        with self.connection.transaction():
            scan_mode = "relaxed_order" if iterative_scan else "off"
            self.connection.execute(f"SET LOCAL hnsw.iterative_scan = {scan_mode}")
            self.connection.execute(f"SET LOCAL hnsw.ef_search = {int(ef_search)}")
            if force_index:
                self.connection.execute("SET LOCAL enable_seqscan = off")
            params: list[object] = [vector.astype(np.float32, copy=False), *filter_params]
            params.append(vector.astype(np.float32, copy=False))
            row = self.connection.execute(sql, params).fetchone()
        document: list[dict[str, Any]] = row[0] if row else []
        plan_root = document[0]["Plan"] if document else {}
        used: list[str] = []
        seq_scans = 0

        def walk(node: dict[str, Any]) -> None:
            nonlocal seq_scans
            if node.get("Node Type") == "Seq Scan":
                seq_scans += 1
            index_name = node.get("Index Name")
            if isinstance(index_name, str) and index_name not in used:
                used.append(index_name)
            for child in node.get("Plans", []):
                if isinstance(child, dict):
                    walk(child)

        if isinstance(plan_root, dict):
            walk(plan_root)
        return QueryPlan(
            query_id=query_id,
            plan=json_dumps(document),
            used_indexes=tuple(used),
            seq_scan_nodes=seq_scans,
        )

    def database_info(self) -> dict[str, object]:
        extensions = self.connection.execute(
            """
            SELECT extname, extversion FROM pg_extension
            WHERE extname IN ('vector', 'pg_trgm')
            ORDER BY extname
            """
        ).fetchall()
        settings = self.connection.execute(
            """
            SELECT
                current_setting('server_version') AS server_version,
                current_setting('server_version_num') AS server_version_num,
                current_setting('shared_buffers') AS shared_buffers,
                current_setting('work_mem') AS work_mem,
                current_setting('max_parallel_workers') AS max_parallel_workers,
                current_setting('random_page_cost') AS random_page_cost,
                current_setting('jit') AS jit
            """
        ).fetchone()
        relation_sizes = self.connection.execute(
            """
            SELECT relname, pg_total_relation_size(oid)
            FROM pg_class
            WHERE relnamespace = 'poc06'::regnamespace
              AND relkind IN ('r', 'i')
            ORDER BY relname
            """
        ).fetchall()
        counts = self.connection.execute(
            """
            SELECT
                (SELECT count(*) FROM poc06.chunks),
                (SELECT count(*) FROM poc06.embeddings)
            """
        ).fetchone()
        self.connection.commit()
        if settings is None or counts is None:
            raise RuntimeError("unable to inspect POC-06 database")
        return {
            "extensions": {name: version for name, version in extensions},
            "settings": {
                "server_version": settings[0],
                "server_version_num": int(settings[1]),
                "shared_buffers": settings[2],
                "work_mem": settings[3],
                "max_parallel_workers": int(str(settings[4])),
                "random_page_cost": float(str(settings[5])),
                "jit": settings[6],
            },
            "chunks": int(counts[0]),
            "embeddings": int(counts[1]),
            "database_size_bytes": self.current_database_size(),
            "relation_sizes": {str(name): int(size) for name, size in relation_sizes},
        }

    def current_database_size(self) -> int:
        row = self.connection.execute("SELECT pg_database_size(current_database())").fetchone()
        self.connection.commit()
        if row is None:
            raise RuntimeError("unable to read database size")
        return int(row[0])


def _hit(row: tuple[object, ...], channel: str) -> RankedHit:
    return RankedHit(
        chunk_id=str(row[0]),
        logical_content_id=str(row[1]),
        source_content_id=str(row[2]),
        creator=str(row[3]),
        platform=str(row[4]),
        body=str(row[5]),
        score=float(cast(float, row[6])),
        channel=channel,
    )


def json_dumps(value: object) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
