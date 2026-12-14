from __future__ import annotations

import asyncio
import copy
import unittest

from finintel_poc03.adapters import BilibiliAdapter, DouyinAdapter
from finintel_poc03.fixtures import FakePlatformTransport, fixture_catalog
from finintel_poc03.models import ErrorCode, LiveState, Platform, PlatformError


class AdapterContractTests(unittest.TestCase):
    def test_both_adapters_normalize_creator_live_and_media(self) -> None:
        for adapter_type, platform, url in (
            (
                BilibiliAdapter,
                Platform.BILIBILI,
                "https://space.bilibili.com/10001",
            ),
            (
                DouyinAdapter,
                Platform.DOUYIN,
                "https://www.douyin.com/user/sec-10001",
            ),
        ):
            transport = FakePlatformTransport(platform)
            adapter = adapter_type(transport)
            creator = asyncio.run(adapter.resolve_creator(url))
            self.assertEqual(creator.platform, platform)
            live = asyncio.run(
                adapter.get_live_status(
                    creator.platform_creator_id,
                    room_id=creator.room_id,
                    web_rid=creator.web_rid,
                )
            )
            self.assertEqual(live.state, LiveState.LIVE)
            media = asyncio.run(
                adapter.resolve_live_media(
                    room_id=creator.room_id,
                    web_rid=creator.web_rid,
                )
            )
            self.assertNotIn("secret-ref", repr(media))
            self.assertEqual(media.platform, platform)

    def test_publication_page_and_detail_for_bilibili(self) -> None:
        transport = FakePlatformTransport(Platform.BILIBILI)
        adapter = BilibiliAdapter(transport)
        page = asyncio.run(adapter.list_publications("creator-1"))
        self.assertTrue(page.has_more)
        self.assertTrue(page.items[0].pinned)
        detail = asyncio.run(adapter.get_publication("BV1POC03FIXTURE"))
        self.assertEqual(len(detail.video_parts), 2)

    def test_douyin_image_text_detail(self) -> None:
        transport = FakePlatformTransport(Platform.DOUYIN)
        catalog = copy.deepcopy(fixture_catalog(Platform.DOUYIN))
        catalog["GET_PUBLICATION"]["summary"]["kind"] = "IMAGE_TEXT"
        transport.catalog = catalog
        adapter = DouyinAdapter(transport)
        detail = asyncio.run(adapter.get_publication("douyin-aweme-30001"))
        self.assertEqual(detail.summary.kind.value, "IMAGE_TEXT")
        self.assertEqual(detail.image_ids, ("img-1", "img-2"))

    def test_schema_mismatch_is_explicit(self) -> None:
        transport = FakePlatformTransport(Platform.BILIBILI)
        transport.catalog["GET_LIVE_STATUS"] = {"state": "LIVE"}
        adapter = BilibiliAdapter(transport)
        with self.assertRaises(PlatformError) as context:
            asyncio.run(adapter.get_live_status("creator", room_id="room"))
        self.assertEqual(context.exception.code, ErrorCode.SCHEMA_CHANGED)

    def test_offline_capabilities_are_unverified(self) -> None:
        adapter = BilibiliAdapter(FakePlatformTransport(Platform.BILIBILI))
        capabilities = asyncio.run(adapter.capabilities())
        self.assertTrue(capabilities)
        self.assertNotIn("SUPPORTED", capabilities.values())


if __name__ == "__main__":
    unittest.main()
