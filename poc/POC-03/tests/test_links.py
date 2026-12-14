from __future__ import annotations

import unittest

from finintel_poc03.links import LinkKind, LinkPolicyError, parse_platform_link
from finintel_poc03.models import Platform


class LinkPolicyTests(unittest.TestCase):
    def test_supported_bilibili_links(self) -> None:
        self.assertEqual(
            parse_platform_link(Platform.BILIBILI, "https://www.bilibili.com/video/BV123").kind,
            LinkKind.VIDEO,
        )
        self.assertEqual(
            parse_platform_link(
                Platform.BILIBILI,
                "https://www.bilibili.com/opus/1036347188778631187",
            ).kind,
            LinkKind.OPUS,
        )
        self.assertEqual(
            parse_platform_link(Platform.BILIBILI, "https://live.bilibili.com/123").kind,
            LinkKind.LIVE_ROOM,
        )
        self.assertTrue(
            parse_platform_link(Platform.BILIBILI, "https://b23.tv/abc").requires_short_resolution
        )

    def test_supported_douyin_links(self) -> None:
        self.assertEqual(
            parse_platform_link(Platform.DOUYIN, "https://www.douyin.com/video/123").kind,
            LinkKind.VIDEO,
        )
        self.assertEqual(
            parse_platform_link(Platform.DOUYIN, "https://www.douyin.com/note/123").kind,
            LinkKind.IMAGE_TEXT,
        )
        live_room = parse_platform_link(
            Platform.DOUYIN,
            "https://live.douyin.com/352031498645?enter_from=profile",
        )
        self.assertEqual(live_room.kind, LinkKind.LIVE_ROOM)
        self.assertEqual(live_room.platform_id, "352031498645")
        self.assertEqual(live_room.normalized_url, "https://live.douyin.com/352031498645")

    def test_douyin_live_room_requires_numeric_web_rid(self) -> None:
        with self.assertRaises(LinkPolicyError):
            parse_platform_link(
                Platform.DOUYIN,
                "https://live.douyin.com/not-a-room",
            )

    def test_unsafe_links_are_rejected(self) -> None:
        invalid = [
            (Platform.BILIBILI, "http://www.bilibili.com/video/BV1"),
            (Platform.BILIBILI, "https://user:pass@www.bilibili.com/video/BV1"),
            (Platform.BILIBILI, "https://www.bilibili.com:8443/video/BV1"),
            (Platform.BILIBILI, "https://127.0.0.1/video/BV1"),
            (Platform.BILIBILI, "https://example.com/video/BV1"),
            (Platform.DOUYIN, "https://www.douyin.com/private/123"),
            (Platform.DOUYIN, "file:///etc/passwd"),
        ]
        for platform, url in invalid:
            with self.subTest(url=url), self.assertRaises(LinkPolicyError):
                parse_platform_link(platform, url)


if __name__ == "__main__":
    unittest.main()
