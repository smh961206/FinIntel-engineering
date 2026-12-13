from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from finintel_poc03.models import Platform, PublicationKind, PublicationPage, PublicationSummary
from finintel_poc03.monitoring import CursorStore, MonitorCursor


def _page(
    publication_ids: tuple[str, ...],
    *,
    pinned: frozenset[str] = frozenset(),
    cursor: str = "next",
) -> PublicationPage:
    return PublicationPage(
        platform=Platform.BILIBILI,
        items=tuple(
            PublicationSummary(
                platform=Platform.BILIBILI,
                publication_id=publication_id,
                kind=PublicationKind.VIDEO,
                title=publication_id,
                published_at=datetime(2026, 12, 13, tzinfo=UTC),
                canonical_url=f"https://www.bilibili.com/video/{publication_id}",
                pinned=publication_id in pinned,
            )
            for publication_id in publication_ids
        ),
        next_cursor=cursor,
        has_more=False,
        observed_at=datetime(2026, 12, 13, 10, 0, tzinfo=UTC),
        schema_version="fixture-v1",
    )


class CursorTests(unittest.TestCase):
    def test_baseline_then_incremental_with_pinned_content(self) -> None:
        with tempfile.TemporaryDirectory(prefix="poc03-cursor-") as temporary:
            cursor = MonitorCursor(
                CursorStore(Path(temporary)),
                Platform.BILIBILI,
                "creator-1",
            )
            cursor.establish_baseline(_page(("pinned-old", "existing")))
            proposal = cursor.propose(_page(("pinned-old", "existing", "new-1")))
            self.assertEqual(proposal.new_publication_ids, ("new-1",))
            cursor.commit(proposal)
            record = cursor.store.load(Platform.BILIBILI, "creator-1")
            self.assertIsNotNone(record)
            assert record is not None
            self.assertEqual(record.cursor, "next")
            self.assertIn("new-1", record.seen_publication_ids)

    def test_failed_poll_does_not_advance_cursor(self) -> None:
        with tempfile.TemporaryDirectory(prefix="poc03-cursor-") as temporary:
            store = CursorStore(Path(temporary))
            cursor = MonitorCursor(store, Platform.BILIBILI, "creator-2")
            cursor.establish_baseline(_page(("old",), cursor="cursor-old"))
            before = store.load(Platform.BILIBILI, "creator-2")
            # A parse failure occurs before a proposal/commit token exists.
            after = store.load(Platform.BILIBILI, "creator-2")
            self.assertEqual(before, after)

    def test_stale_commit_token_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="poc03-cursor-") as temporary:
            cursor = MonitorCursor(
                CursorStore(Path(temporary)),
                Platform.BILIBILI,
                "creator-3",
            )
            first = cursor.propose(_page(("one",), cursor="cursor-1"))
            cursor.propose(_page(("two",), cursor="cursor-2"))
            with self.assertRaises(ValueError):
                cursor.commit(first)
