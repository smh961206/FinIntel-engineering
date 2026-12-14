from __future__ import annotations

import hashlib
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Barrier
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .models import Decision

DbConnection = psycopg.Connection[dict[str, Any]]


@dataclass(frozen=True)
class Group:
    index: int
    creator_id: uuid.UUID
    left_id: uuid.UUID
    right_id: uuid.UUID
    left_publication_id: uuid.UUID
    right_publication_id: uuid.UUID
    exact: bool

    @property
    def review_id(self) -> uuid.UUID:
        return uuid.uuid5(uuid.NAMESPACE_URL, f"poc05-review:{self.pair_key}")

    @property
    def pair_key(self) -> str:
        return hashlib.sha256(f"{self.left_id}:{self.right_id}".encode()).hexdigest()


def _connect(dsn: str) -> DbConnection:
    return psycopg.connect(
        dsn,
        autocommit=False,
        row_factory=dict_row,
        connect_timeout=10,
    )


def apply_schema(dsn: str, schema_path: Path) -> None:
    sql = schema_path.read_text(encoding="utf-8")
    statements = [statement.strip() for statement in sql.split(";") if statement.strip()]
    with psycopg.connect(dsn, autocommit=True) as connection:
        for statement in statements:
            connection.execute(statement)


def _initialize_groups(dsn: str) -> list[Group]:
    groups: list[Group] = []
    with _connect(dsn) as connection:  # noqa: SIM117
        with connection.transaction():
            for index in range(50):
                creator_id = uuid.uuid4()
                first_id = uuid.uuid4()
                second_id = uuid.uuid4()
                left_id, right_id = sorted((first_id, second_id))
                left_publication_id = uuid.uuid4()
                right_publication_id = uuid.uuid4()
                exact = index % 2 == 0
                connection.execute(
                    "INSERT INTO poc05.creators(id, display_name) VALUES (%s, %s)",
                    (creator_id, f"synthetic-creator-{index:02d}"),
                )
                connection.execute(
                    """
                    INSERT INTO poc05.contents(id, creator_id, kind, title)
                    VALUES (%s, %s, 'video', %s), (%s, %s, 'video', %s)
                    """,
                    (
                        left_id,
                        creator_id,
                        f"finintel synthetic pair {index:02d} platform left",
                        right_id,
                        creator_id,
                        f"finintel synthetic pair {index:02d} platform right",
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO poc05.publications(
                        id, creator_id, content_id, platform, external_id, title
                    )
                    VALUES
                        (%s, %s, %s, 'bilibili', %s, %s),
                        (%s, %s, %s, 'douyin', %s, %s)
                    """,
                    (
                        left_publication_id,
                        creator_id,
                        left_id,
                        f"poc05-left-{index:02d}",
                        "same content, platform metadata left",
                        right_publication_id,
                        creator_id,
                        right_id,
                        f"poc05-right-{index:02d}",
                        "same content, platform metadata right",
                    ),
                )
                for content_id, reference_suffix in (
                    (left_id, "left"),
                    (right_id, "right"),
                ):
                    connection.execute(
                        """
                        INSERT INTO poc05.external_refs(id, content_id, reference_key)
                        VALUES (%s, %s, %s)
                        """,
                        (
                            uuid.uuid4(),
                            content_id,
                            f"poc05-group-{index:02d}:{reference_suffix}",
                        ),
                    )
                    connection.execute(
                        """
                        INSERT INTO poc05.fingerprints(
                            content_id, algorithm, algorithm_version, value, metadata
                        )
                        VALUES (%s, 'poc05-candidate', 'v1', %s, %s)
                        """,
                        (
                            content_id,
                            hashlib.sha256(f"{index:02d}:{content_id}".encode()).hexdigest(),
                            Jsonb({"exact": exact, "index": index}),
                        ),
                    )
                groups.append(
                    Group(
                        index=index,
                        creator_id=creator_id,
                        left_id=left_id,
                        right_id=right_id,
                        left_publication_id=left_publication_id,
                        right_publication_id=right_publication_id,
                        exact=exact,
                    )
                )
    return groups


def _lock_creator(connection: DbConnection, creator_id: uuid.UUID) -> datetime:
    row = connection.execute(
        """
        SELECT clock_timestamp() AS acquired_at
        FROM poc05.creators
        WHERE id = %s
        FOR UPDATE
        """,
        (creator_id,),
    ).fetchone()
    if row is None:
        raise RuntimeError(f"creator not found: {creator_id}")
    # Keep the short business transaction open long enough for the paired worker
    # to demonstrably contend on the same creator lock. No I/O occurs while locked.
    connection.execute("SELECT pg_sleep(0.02)")
    acquired_at = row["acquired_at"]
    if not isinstance(acquired_at, datetime):
        raise RuntimeError("clock_timestamp did not return datetime")
    return acquired_at


def _resolve_content(connection: DbConnection, content_id: uuid.UUID) -> uuid.UUID:
    row = connection.execute(
        """
        WITH RECURSIVE chain(id, merged_into_id, depth) AS (
            SELECT id, merged_into_id, 0
            FROM poc05.contents
            WHERE id = %s
            UNION ALL
            SELECT content.id, content.merged_into_id, chain.depth + 1
            FROM poc05.contents AS content
            JOIN chain ON content.id = chain.merged_into_id
            WHERE chain.depth < 100
        )
        SELECT id
        FROM chain
        WHERE merged_into_id IS NULL
        LIMIT 1
        """,
        (content_id,),
    ).fetchone()
    if row is None:
        raise RuntimeError(f"content merge chain is missing or cyclic: {content_id}")
    resolved: uuid.UUID = row["id"]
    return resolved


def _ensure_stage_reuse(
    connection: DbConnection,
    *,
    content_id: uuid.UUID,
    stage: str,
    input_kind: str,
    input_signature: str,
    config_signature: str,
    reuse_scope: str,
) -> uuid.UUID:
    row = connection.execute(
        """
        INSERT INTO poc05.stage_intents(
            id, stage, input_kind, input_signature, config_signature
        )
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (stage, input_kind, input_signature, config_signature)
        DO UPDATE SET stage = EXCLUDED.stage
        RETURNING id
        """,
        (
            uuid.uuid4(),
            stage,
            input_kind,
            input_signature,
            config_signature,
        ),
    ).fetchone()
    if row is None:
        raise RuntimeError("stage intent upsert returned no row")
    intent_id: uuid.UUID = row["id"]
    connection.execute(
        """
        INSERT INTO poc05.content_stage_reuses(content_id, stage_intent_id, reuse_scope)
        VALUES (%s, %s, %s)
        ON CONFLICT DO NOTHING
        """,
        (content_id, intent_id, reuse_scope),
    )
    return intent_id


def _ensure_pair_reuses(
    connection: DbConnection,
    *,
    content_id: uuid.UUID,
    pair_key: str,
    exact: bool,
) -> None:
    variant = "exact" if exact else "reviewed"
    signatures = (
        ("asr", "audio", f"{pair_key}:{variant}:audio", "poc05-config-v1", "audio-exact"),
        ("vision", "visual", f"{pair_key}:{variant}:visual", "poc05-config-v1", "full"),
        ("summary", "content", f"{pair_key}:{variant}:full", "poc05-config-v1", "full"),
    )
    for stage, input_kind, input_signature, config_signature, reuse_scope in signatures:
        _ensure_stage_reuse(
            connection,
            content_id=content_id,
            stage=stage,
            input_kind=input_kind,
            input_signature=input_signature,
            config_signature=config_signature,
            reuse_scope=reuse_scope,
        )


def _merge_contents(
    connection: DbConnection,
    *,
    creator_id: uuid.UUID,
    left_id: uuid.UUID,
    right_id: uuid.UUID,
    review_id: uuid.UUID | None,
    actor: str,
) -> uuid.UUID:
    left_canonical = _resolve_content(connection, left_id)
    right_canonical = _resolve_content(connection, right_id)
    if left_canonical == right_canonical:
        return left_canonical
    target_id, source_id = sorted((left_canonical, right_canonical))
    publication_rows = connection.execute(
        """
        SELECT id
        FROM poc05.publications
        WHERE content_id = %s
        ORDER BY id
        """,
        (source_id,),
    ).fetchall()
    publication_ids = [str(row["id"]) for row in publication_rows]
    connection.execute(
        "UPDATE poc05.contents SET merged_into_id = %s WHERE id = %s",
        (target_id, source_id),
    )
    connection.execute(
        """
        UPDATE poc05.publications
        SET content_id = %s
        WHERE content_id = %s
        """,
        (target_id, source_id),
    )
    connection.execute(
        """
        INSERT INTO poc05.merge_operations(
            id, review_id, source_id, target_id, operation,
            reverse_of, before_after, actor
        )
        VALUES (%s, %s, %s, %s, 'merge', NULL, %s, %s)
        """,
        (
            uuid.uuid4(),
            review_id,
            source_id,
            target_id,
            Jsonb(
                {
                    "creator_id": str(creator_id),
                    "publication_ids": publication_ids,
                    "merged_into_id": str(target_id),
                }
            ),
            actor,
        ),
    )
    return target_id


def _apply_discovery(
    connection: DbConnection,
    *,
    creator_id: uuid.UUID,
    left_id: uuid.UUID,
    right_id: uuid.UUID,
    pair_key: str,
    exact: bool,
    decision: Decision,
) -> tuple[dict[str, Any], datetime]:
    with connection.transaction():
        acquired_at = _lock_creator(connection, creator_id)
        left_canonical = _resolve_content(connection, left_id)
        right_canonical = _resolve_content(connection, right_id)
        if left_canonical == right_canonical:
            _ensure_pair_reuses(
                connection,
                content_id=left_canonical,
                pair_key=pair_key,
                exact=exact,
            )
            return {"outcome": "ALREADY_SAME", "canonical_id": str(left_canonical)}, acquired_at
        if decision is Decision.AUTO_REUSE:
            target_id = _merge_contents(
                connection,
                creator_id=creator_id,
                left_id=left_canonical,
                right_id=right_canonical,
                review_id=None,
                actor="poc05-policy-exact",
            )
            _ensure_pair_reuses(
                connection,
                content_id=target_id,
                pair_key=pair_key,
                exact=exact,
            )
            return {"outcome": "MERGED", "canonical_id": str(target_id)}, acquired_at
        if decision is Decision.CANDIDATE_REVIEW:
            review_left, review_right = sorted((left_canonical, right_canonical))
            review_id = uuid.uuid5(uuid.NAMESPACE_URL, f"poc05-review:{pair_key}")
            inserted = connection.execute(
                """
                INSERT INTO poc05.dedup_reviews(
                    id, creator_id, left_id, right_id, algorithm_version, signals, state
                )
                VALUES (%s, %s, %s, %s, 'poc05-local-v1', %s, 'PENDING')
                ON CONFLICT (left_id, right_id, algorithm_version) DO NOTHING
                RETURNING id
                """,
                (
                    review_id,
                    creator_id,
                    review_left,
                    review_right,
                    Jsonb({"decision": decision.value, "pair_key": pair_key}),
                ),
            ).fetchone()
            review_row = connection.execute(
                """
                SELECT id
                FROM poc05.dedup_reviews
                WHERE left_id = %s
                  AND right_id = %s
                  AND algorithm_version = 'poc05-local-v1'
                """,
                (review_left, review_right),
            ).fetchone()
            if review_row is None:
                raise RuntimeError("dedup review could not be read after upsert")
            return {
                "outcome": "REVIEW_CREATED" if inserted is not None else "REVIEW_EXISTING",
                "review_id": str(review_row["id"]),
            }, acquired_at
        return {"outcome": "NO_MERGE", "decision": decision.value}, acquired_at


def _confirm_review(
    connection: DbConnection,
    *,
    review_id: uuid.UUID,
    pair_key: str,
    exact: bool,
) -> tuple[dict[str, Any], datetime]:
    with connection.transaction():
        creator_row = connection.execute(
            "SELECT creator_id FROM poc05.dedup_reviews WHERE id = %s",
            (review_id,),
        ).fetchone()
        if creator_row is None:
            raise RuntimeError(f"dedup review not found: {review_id}")
        creator_id: uuid.UUID = creator_row["creator_id"]
        acquired_at = _lock_creator(connection, creator_id)
        review = connection.execute(
            """
            SELECT id, left_id, right_id, state
            FROM poc05.dedup_reviews
            WHERE id = %s
            FOR UPDATE
            """,
            (review_id,),
        ).fetchone()
        if review is None:
            raise RuntimeError(f"dedup review disappeared: {review_id}")
        if review["state"] == "CONFIRMED":
            canonical_id = _resolve_content(connection, review["left_id"])
            _ensure_pair_reuses(
                connection,
                content_id=canonical_id,
                pair_key=pair_key,
                exact=exact,
            )
            return {"outcome": "ALREADY_CONFIRMED", "canonical_id": str(canonical_id)}, acquired_at
        if review["state"] != "PENDING":
            raise RuntimeError(f"cannot confirm review state {review['state']}")
        target_id = _merge_contents(
            connection,
            creator_id=creator_id,
            left_id=review["left_id"],
            right_id=review["right_id"],
            review_id=review_id,
            actor="poc05-review-confirmed",
        )
        connection.execute(
            """
            UPDATE poc05.dedup_reviews
            SET state = 'CONFIRMED', resolved_at = clock_timestamp()
            WHERE id = %s
            """,
            (review_id,),
        )
        _ensure_pair_reuses(
            connection,
            content_id=target_id,
            pair_key=pair_key,
            exact=exact,
        )
        return {"outcome": "CONFIRMED", "canonical_id": str(target_id)}, acquired_at


def _split_content(
    connection: DbConnection,
    *,
    creator_id: uuid.UUID,
    source_id: uuid.UUID,
) -> tuple[dict[str, Any], datetime]:
    with connection.transaction():
        acquired_at = _lock_creator(connection, creator_id)
        source = connection.execute(
            """
            SELECT merged_into_id
            FROM poc05.contents
            WHERE id = %s
            FOR UPDATE
            """,
            (source_id,),
        ).fetchone()
        if source is None:
            raise RuntimeError(f"merge source not found: {source_id}")
        target_id: uuid.UUID | None = source["merged_into_id"]
        if target_id is None:
            return {"outcome": "ALREADY_SPLIT", "source_id": str(source_id)}, acquired_at
        merge_row = connection.execute(
            """
            SELECT operation.id, operation.before_after
            FROM poc05.merge_operations AS operation
            WHERE operation.source_id = %s
              AND operation.target_id = %s
              AND operation.operation = 'merge'
              AND NOT EXISTS (
                  SELECT 1
                  FROM poc05.merge_operations AS reversal
                  WHERE reversal.reverse_of = operation.id
              )
            ORDER BY operation.created_at DESC
            LIMIT 1
            """,
            (source_id, target_id),
        ).fetchone()
        if merge_row is None:
            raise RuntimeError(f"merge operation not found for {source_id}->{target_id}")
        snapshot = merge_row["before_after"]
        publication_ids = [uuid.UUID(value) for value in snapshot.get("publication_ids", [])]
        if publication_ids:
            connection.execute(
                """
                UPDATE poc05.publications
                SET content_id = %s
                WHERE id = ANY(%s)
                """,
                (source_id, publication_ids),
            )
        connection.execute(
            "UPDATE poc05.contents SET merged_into_id = NULL WHERE id = %s",
            (source_id,),
        )
        connection.execute(
            """
            INSERT INTO poc05.merge_operations(
                id, review_id, source_id, target_id, operation,
                reverse_of, before_after, actor
            )
            VALUES (%s, NULL, %s, %s, 'split', %s, %s, 'poc05-review-split')
            """,
            (
                uuid.uuid4(),
                source_id,
                target_id,
                merge_row["id"],
                Jsonb(
                    {
                        "publication_ids": [str(value) for value in publication_ids],
                        "restored_content_id": str(source_id),
                    }
                ),
            ),
        )
        return {
            "outcome": "SPLIT",
            "source_id": str(source_id),
            "target_id": str(target_id),
        }, acquired_at


def _run_pair_race(
    dsn: str,
    pairs: list[
        tuple[
            Callable[[DbConnection], tuple[dict[str, Any], datetime]],
            Callable[[DbConnection], tuple[dict[str, Any], datetime]],
        ]
    ],
) -> list[list[dict[str, Any]]]:
    tasks: list[tuple[Barrier, Callable[[DbConnection], tuple[dict[str, Any], datetime]]]] = []
    for first, second in pairs:
        barrier = Barrier(2)
        tasks.append((barrier, first))
        tasks.append((barrier, second))

    def execute(
        task: tuple[
            Barrier,
            Callable[[DbConnection], tuple[dict[str, Any], datetime]],
        ],
    ) -> dict[str, Any]:
        barrier, operation = task
        with _connect(dsn) as connection:
            connection.execute("SELECT 1")
            connection.commit()
            barrier.wait(timeout=60)
            started_at = time.time()
            payload, lock_acquired_at = operation(connection)
            finished_at = time.time()
            connection.commit()
        return {
            **payload,
            "started_at_unix": started_at,
            "finished_at_unix": finished_at,
            "lock_acquired_at": lock_acquired_at.isoformat(),
        }

    with ThreadPoolExecutor(max_workers=len(tasks)) as executor:
        results = list(executor.map(execute, tasks))
    return [results[index : index + 2] for index in range(0, len(results), 2)]


def _group_snapshot(
    connection: DbConnection,
    group: Group,
) -> dict[str, Any]:
    content_rows = connection.execute(
        """
        SELECT id, merged_into_id
        FROM poc05.contents
        WHERE creator_id = %s
        ORDER BY id
        """,
        (group.creator_id,),
    ).fetchall()
    active_count = sum(1 for row in content_rows if row["merged_into_id"] is None)
    merged_count = len(content_rows) - active_count
    publication_rows = connection.execute(
        """
        SELECT content_id
        FROM poc05.publications
        WHERE creator_id = %s
        """,
        (group.creator_id,),
    ).fetchall()
    review_rows = connection.execute(
        """
        SELECT state
        FROM poc05.dedup_reviews
        WHERE creator_id = %s
        """,
        (group.creator_id,),
    ).fetchall()
    operation_rows = connection.execute(
        """
        SELECT operation, actor
        FROM poc05.merge_operations AS operation
        JOIN poc05.contents AS content ON content.id = operation.source_id
        WHERE content.creator_id = %s
        """,
        (group.creator_id,),
    ).fetchall()
    pair_prefix = group.pair_key
    intent_count = connection.execute(
        """
        SELECT COUNT(DISTINCT intent.id) AS n
        FROM poc05.stage_intents AS intent
        JOIN poc05.content_stage_reuses AS reuse ON reuse.stage_intent_id = intent.id
        JOIN poc05.contents AS content ON content.id = reuse.content_id
        WHERE content.creator_id = %s
          AND intent.input_signature LIKE %s
        """,
        (group.creator_id, f"{pair_prefix}:%"),
    ).fetchone()
    reuse_count = connection.execute(
        """
        SELECT COUNT(*) AS n
        FROM poc05.content_stage_reuses AS reuse
        JOIN poc05.contents AS content ON content.id = reuse.content_id
        WHERE content.creator_id = %s
        """,
        (group.creator_id,),
    ).fetchone()
    external_rows = connection.execute(
        """
        SELECT ref.id, chain.id AS resolved_id
        FROM poc05.external_refs AS ref
        JOIN poc05.contents AS content ON content.id = ref.content_id
        LEFT JOIN LATERAL (
            WITH RECURSIVE walk(id, merged_into_id, depth) AS (
                SELECT current.id, current.merged_into_id, 0
                FROM poc05.contents AS current
                WHERE current.id = ref.content_id
                UNION ALL
                SELECT parent.id, parent.merged_into_id, walk.depth + 1
                FROM poc05.contents AS parent
                JOIN walk ON parent.id = walk.merged_into_id
                WHERE walk.depth < 100
            )
            SELECT id
            FROM walk
            WHERE merged_into_id IS NULL
            LIMIT 1
        ) AS chain ON TRUE
        WHERE content.creator_id = %s
        """,
        (group.creator_id,),
    ).fetchall()
    return {
        "index": group.index,
        "exact_group": group.exact,
        "content_rows": len(content_rows),
        "active_contents": active_count,
        "merged_contents": merged_count,
        "distinct_publication_contents": len({str(row["content_id"]) for row in publication_rows}),
        "reviews": [row["state"] for row in review_rows],
        "merge_operations": [
            {"operation": row["operation"], "actor": row["actor"]} for row in operation_rows
        ],
        "stage_intent_count": int(intent_count["n"]) if intent_count else 0,
        "stage_reuse_count": int(reuse_count["n"]) if reuse_count else 0,
        "external_refs": len(external_rows),
        "resolved_external_refs": sum(1 for row in external_rows if row["resolved_id"] is not None),
        "distinct_resolved_external_refs": len(
            {str(row["resolved_id"]) for row in external_rows if row["resolved_id"] is not None}
        ),
    }


def _add_check(
    checks: list[dict[str, Any]],
    name: str,
    passed: bool,
    detail: str,
) -> None:
    checks.append({"name": name, "passed": passed, "detail": detail})


def _run_audio_only_stage_reuse_case(dsn: str) -> dict[str, Any]:
    creator_id = uuid.uuid4()
    first_id = uuid.uuid4()
    second_id = uuid.uuid4()
    with _connect(dsn) as connection:
        with connection.transaction():
            connection.execute(
                "INSERT INTO poc05.creators(id, display_name) VALUES (%s, %s)",
                (creator_id, "poc05 same-audio visual-delta"),
            )
            connection.execute(
                """
                INSERT INTO poc05.contents(id, creator_id, kind, title)
                VALUES
                    (%s, %s, 'video', 'base speech with chart A'),
                    (%s, %s, 'video', 'base speech with added chart B')
                """,
                (first_id, creator_id, second_id, creator_id),
            )
            connection.execute(
                """
                INSERT INTO poc05.publications(
                    id, creator_id, content_id, platform, external_id, title
                )
                VALUES
                    (%s, %s, %s, 'bilibili', %s, 'chart A'),
                    (%s, %s, %s, 'douyin', %s, 'chart B')
                """,
                (
                    uuid.uuid4(),
                    creator_id,
                    first_id,
                    f"poc05-audio-only-a-{creator_id}",
                    uuid.uuid4(),
                    creator_id,
                    second_id,
                    f"poc05-audio-only-b-{creator_id}",
                ),
            )
            pair_key = hashlib.sha256(f"{creator_id}:audio-visual-delta".encode()).hexdigest()
            outcome, _ = _apply_discovery(
                connection,
                creator_id=creator_id,
                left_id=first_id,
                right_id=second_id,
                pair_key=pair_key,
                exact=True,
                decision=Decision.AUDIO_REUSE_ONLY,
            )
            if outcome["outcome"] != "NO_MERGE":
                raise RuntimeError(f"audio-only case unexpectedly merged: {outcome}")
            for content_id, label in ((first_id, "a"), (second_id, "b")):
                _ensure_stage_reuse(
                    connection,
                    content_id=content_id,
                    stage="asr",
                    input_kind="audio",
                    input_signature=f"{pair_key}:shared-exact-audio",
                    config_signature="poc04-asr-config-v1",
                    reuse_scope="exact-audio",
                )
                _ensure_stage_reuse(
                    connection,
                    content_id=content_id,
                    stage="vision",
                    input_kind="visual",
                    input_signature=f"{pair_key}:visual:{label}",
                    config_signature="poc04-vision-config-v1",
                    reuse_scope="full",
                )
                _ensure_stage_reuse(
                    connection,
                    content_id=content_id,
                    stage="summary",
                    input_kind="content",
                    input_signature=f"{pair_key}:full:{label}",
                    config_signature="summary-config-v1",
                    reuse_scope="full",
                )
        rows = connection.execute(
            """
            SELECT intent.stage, COUNT(DISTINCT intent.id) AS intent_count,
                   COUNT(*) AS reuse_count
            FROM poc05.stage_intents AS intent
            JOIN poc05.content_stage_reuses AS reuse ON reuse.stage_intent_id = intent.id
            JOIN poc05.contents AS content ON content.id = reuse.content_id
            WHERE content.creator_id = %s
            GROUP BY intent.stage
            ORDER BY intent.stage
            """,
            (creator_id,),
        ).fetchall()
        content_rows = connection.execute(
            """
            SELECT COUNT(*) FILTER (WHERE merged_into_id IS NULL) AS active,
                   COUNT(*) FILTER (WHERE merged_into_id IS NOT NULL) AS merged
            FROM poc05.contents
            WHERE creator_id = %s
            """,
            (creator_id,),
        ).fetchone()
    stage_counts = {
        row["stage"]: {
            "intent_count": int(row["intent_count"]),
            "reuse_count": int(row["reuse_count"]),
        }
        for row in rows
    }
    passed = (
        content_rows is not None
        and int(content_rows["active"]) == 2
        and int(content_rows["merged"]) == 0
        and stage_counts
        == {
            "asr": {"intent_count": 1, "reuse_count": 2},
            "summary": {"intent_count": 2, "reuse_count": 2},
            "vision": {"intent_count": 2, "reuse_count": 2},
        }
    )
    return {
        "case": "same_exact_audio_with_visual_delta",
        "passed": passed,
        "active_contents": 0 if content_rows is None else int(content_rows["active"]),
        "merged_contents": 0 if content_rows is None else int(content_rows["merged"]),
        "stage_counts": stage_counts,
    }


def _discovery_operation(
    selected: Group,
    selected_decision: Decision,
) -> Callable[[DbConnection], tuple[dict[str, Any], datetime]]:
    def run_operation(connection: DbConnection) -> tuple[dict[str, Any], datetime]:
        return _apply_discovery(
            connection,
            creator_id=selected.creator_id,
            left_id=selected.left_id,
            right_id=selected.right_id,
            pair_key=selected.pair_key,
            exact=selected.exact,
            decision=selected_decision,
        )

    return run_operation


def _confirmation_operation(
    selected: Group,
) -> Callable[[DbConnection], tuple[dict[str, Any], datetime]]:
    def run_operation(connection: DbConnection) -> tuple[dict[str, Any], datetime]:
        return _confirm_review(
            connection,
            review_id=selected.review_id,
            pair_key=selected.pair_key,
            exact=selected.exact,
        )

    return run_operation


def _split_operation(
    selected_creator: uuid.UUID,
    selected_source: uuid.UUID,
) -> Callable[[DbConnection], tuple[dict[str, Any], datetime]]:
    def run_operation(connection: DbConnection) -> tuple[dict[str, Any], datetime]:
        return _split_content(
            connection,
            creator_id=selected_creator,
            source_id=selected_source,
        )

    return run_operation


def run_db_gate(dsn: str, schema_path: Path) -> dict[str, Any]:
    apply_schema(dsn, schema_path)
    groups = _initialize_groups(dsn)
    checks: list[dict[str, Any]] = []

    discovery_pairs = []
    for group in groups:
        decision = Decision.AUTO_REUSE if group.exact else Decision.CANDIDATE_REVIEW
        operation = _discovery_operation(group, decision)
        discovery_pairs.append((operation, operation))

    started = time.perf_counter()
    discovery_races = _run_pair_race(dsn, discovery_pairs)
    discovery_elapsed = time.perf_counter() - started
    with _connect(dsn) as connection:
        phase_one = [_group_snapshot(connection, group) for group in groups]

    discovery_overlap = 0
    for race in discovery_races:
        first, second = race
        if (
            first["started_at_unix"] <= second["finished_at_unix"]
            and second["started_at_unix"] <= first["finished_at_unix"]
        ):
            discovery_overlap += 1
    _add_check(
        checks,
        "phase1_50_groups_started_concurrently",
        len(discovery_races) == 50 and discovery_overlap == 50,
        f"pairs={len(discovery_races)} observed_overlap={discovery_overlap}",
    )

    exact_snapshots = [item for item in phase_one if item["exact_group"]]
    review_snapshots = [item for item in phase_one if not item["exact_group"]]
    _add_check(
        checks,
        "phase1_exact_groups_auto_merged_once",
        all(
            item["active_contents"] == 1
            and item["merged_contents"] == 1
            and item["distinct_publication_contents"] == 1
            and len(item["merge_operations"]) == 1
            and item["merge_operations"][0]["actor"] == "poc05-policy-exact"
            and item["stage_intent_count"] == 3
            and not item["reviews"]
            for item in exact_snapshots
        ),
        f"groups={len(exact_snapshots)}",
    )
    _add_check(
        checks,
        "phase1_approximate_groups_not_auto_merged",
        all(
            item["active_contents"] == 2
            and item["merged_contents"] == 0
            and item["distinct_publication_contents"] == 2
            and not item["merge_operations"]
            and item["reviews"] == ["PENDING"]
            and item["stage_intent_count"] == 0
            for item in review_snapshots
        ),
        f"groups={len(review_snapshots)}",
    )

    confirm_pairs = []
    review_groups = [group for group in groups if not group.exact]
    for group in review_groups:
        operation = _confirmation_operation(group)
        confirm_pairs.append((operation, operation))
    started = time.perf_counter()
    confirm_races = _run_pair_race(dsn, confirm_pairs)
    confirm_elapsed = time.perf_counter() - started
    with _connect(dsn) as connection:
        phase_two = [_group_snapshot(connection, group) for group in groups]

    confirm_overlap = sum(
        1
        for first, second in confirm_races
        if first["started_at_unix"] <= second["finished_at_unix"]
        and second["started_at_unix"] <= first["finished_at_unix"]
    )
    _add_check(
        checks,
        "phase2_25_confirm_races_serialized",
        len(confirm_races) == 25 and confirm_overlap == 25,
        f"pairs={len(confirm_races)} observed_overlap={confirm_overlap}",
    )
    _add_check(
        checks,
        "phase2_each_confirmed_review_merged_once",
        all(
            item["active_contents"] == 1
            and item["merged_contents"] == 1
            and item["distinct_publication_contents"] == 1
            and item["reviews"] == ["CONFIRMED"]
            and len(item["merge_operations"]) == 1
            and item["merge_operations"][0]["actor"] == "poc05-review-confirmed"
            and item["stage_intent_count"] == 3
            for item in phase_two
            if not item["exact_group"]
        ),
        "review groups must have exactly one confirmed merge and one logical stage set",
    )

    after_merge_refs = sum(item["resolved_external_refs"] for item in phase_two)
    _add_check(
        checks,
        "old_references_resolve_after_merge",
        after_merge_refs == 100 and all(item["external_refs"] == 2 for item in phase_two),
        f"resolved={after_merge_refs}/100",
    )

    split_group_indexes = set(range(0, 20, 2)) | set(range(1, 21, 2))
    split_groups = [group for group in groups if group.index in split_group_indexes]
    split_pairs = []
    for group in split_groups:
        source_id = group.right_id
        operation = _split_operation(group.creator_id, source_id)
        split_pairs.append((operation, operation))
    started = time.perf_counter()
    split_races = _run_pair_race(dsn, split_pairs)
    split_elapsed = time.perf_counter() - started
    with _connect(dsn) as connection:
        phase_three = [_group_snapshot(connection, group) for group in groups]
        invalid_duplicate_intents = connection.execute(
            """
            SELECT COUNT(*) AS n
            FROM (
                SELECT stage, input_kind, input_signature, config_signature
                FROM poc05.stage_intents
                GROUP BY stage, input_kind, input_signature, config_signature
                HAVING COUNT(*) > 1
            ) AS duplicate_groups
            """
        ).fetchone()
        total_intents = connection.execute(
            "SELECT COUNT(*) AS n FROM poc05.stage_intents"
        ).fetchone()
        total_reuses = connection.execute(
            "SELECT COUNT(*) AS n FROM poc05.content_stage_reuses"
        ).fetchone()

    split_overlap = sum(
        1
        for first, second in split_races
        if first["started_at_unix"] <= second["finished_at_unix"]
        and second["started_at_unix"] <= first["finished_at_unix"]
    )
    _add_check(
        checks,
        "phase3_20_split_races_serialized",
        len(split_races) == 20 and split_overlap == 20,
        f"pairs={len(split_races)} observed_overlap={split_overlap}",
    )
    split_snapshots = [item for item in phase_three if item["index"] in split_group_indexes]
    unsplit_snapshots = [item for item in phase_three if item["index"] not in split_group_indexes]
    _add_check(
        checks,
        "phase3_split_restores_both_contents_once",
        all(
            item["active_contents"] == 2
            and item["merged_contents"] == 0
            and item["distinct_publication_contents"] == 2
            and sum(1 for op in item["merge_operations"] if op["operation"] == "split") == 1
            and sum(1 for op in item["merge_operations"] if op["operation"] == "merge") == 1
            and item["external_refs"] == 2
            and item["resolved_external_refs"] == 2
            and item["distinct_resolved_external_refs"] == 2
            for item in split_snapshots
        ),
        f"groups={len(split_snapshots)}",
    )
    _add_check(
        checks,
        "phase3_unsplit_groups_remain_merged",
        all(
            item["active_contents"] == 1
            and item["merged_contents"] == 1
            and item["resolved_external_refs"] == 2
            and item["distinct_resolved_external_refs"] == 1
            for item in unsplit_snapshots
        ),
        f"groups={len(unsplit_snapshots)}",
    )
    _add_check(
        checks,
        "no_duplicate_logical_stage_intent",
        invalid_duplicate_intents is not None
        and int(invalid_duplicate_intents["n"]) == 0
        and total_intents is not None
        and int(total_intents["n"]) == 150
        and total_reuses is not None
        and int(total_reuses["n"]) == 150,
        (
            "duplicate_groups="
            f"{0 if invalid_duplicate_intents is None else int(invalid_duplicate_intents['n'])} "
            f"intents={0 if total_intents is None else int(total_intents['n'])} "
            f"reuses={0 if total_reuses is None else int(total_reuses['n'])}"
        ),
    )

    audio_only = _run_audio_only_stage_reuse_case(dsn)
    _add_check(
        checks,
        "same_audio_visual_delta_reuses_only_asr",
        audio_only["passed"],
        f"active={audio_only['active_contents']} stage_counts={audio_only['stage_counts']}",
    )

    server_info = _server_info(dsn)
    return {
        "status": "passed" if all(item["passed"] for item in checks) else "failed",
        "server": server_info,
        "scenario": {
            "groups": 50,
            "discovery_attempts": 100,
            "review_confirmation_attempts": 50,
            "split_attempts": 40,
            "exact_auto_groups": 25,
            "review_then_confirm_groups": 25,
            "split_groups": 20,
            "remaining_merged_groups": 30,
        },
        "timings_seconds": {
            "phase1_discovery_50_groups": round(discovery_elapsed, 6),
            "phase2_confirm_25_groups": round(confirm_elapsed, 6),
            "phase3_split_20_groups": round(split_elapsed, 6),
        },
        "race_evidence": {
            "phase1_overlap_groups": discovery_overlap,
            "phase2_overlap_groups": confirm_overlap,
            "phase3_overlap_groups": split_overlap,
        },
        "checks": checks,
        "phase1_group_snapshots": phase_one,
        "phase2_group_snapshots": phase_two,
        "phase3_group_snapshots": phase_three,
        "audio_only_visual_delta": audio_only,
    }


def _server_info(dsn: str) -> dict[str, str]:
    with _connect(dsn) as connection:
        version = connection.execute("SHOW server_version").fetchone()
        database = connection.execute("SELECT current_database() AS name").fetchone()
        connection_parameter = connection.execute("SHOW max_connections").fetchone()
    return {
        "postgresql_version": "" if version is None else str(version["server_version"]),
        "database": "" if database is None else str(database["name"]),
        "max_connections": ""
        if connection_parameter is None
        else str(connection_parameter["max_connections"]),
    }
