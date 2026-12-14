from __future__ import annotations

from types import SimpleNamespace
from typing import cast

from finintel_poc03 import stage_b
from playwright.sync_api import Request


def test_bilibili_creator_summary_uses_real_response_shape() -> None:
    meter = stage_b.RequestMeter()
    meter.json_documents["/x/space/wbi/acc/info"] = {
        "data": {
            "mid": 2137589551,
            "name": "fixture creator",
            "live_room": {"roomStatus": 0, "roomid": 32770304, "title": "fixture room"},
        }
    }
    meter.json_documents["/x/space/navnum"] = {"data": {"video": 10, "article": 2, "dynamic": 3}}
    meter.json_documents["/x/space/wbi/arc/search"] = {
        "data": {"list": {"vlist": [{"bvid": "BV1fixture", "title": "fixture video"}]}}
    }
    meter.json_documents["/x/space/wbi/article"] = {
        "data": {"articles": [{"id": 42, "title": "fixture article", "publish_time": 1}]}
    }
    meter.json_documents["/x/polymer/web-dynamic/v1/opus/feed/space"] = {
        "data": {
            "items": [
                {
                    "opus_id": "opus-fixture",
                    "type": "DYNAMIC_TYPE_DRAW",
                    "modules": {
                        "module_dynamic": {
                            "major": {
                                "type": "MAJOR_TYPE_OPUS",
                                "opus": {"pics": [{"url": "https://i0.hdslb.com/a.jpg"}]},
                            }
                        }
                    },
                }
            ]
        }
    }

    summary = stage_b._bilibili_creator_summary(meter)

    assert summary["identity_label"] == "fixture creator"
    assert summary["live"]["state"] == "UNKNOWN"
    assert summary["recent_publications"][0]["publication_id"] == "BV1fixture"
    assert summary["recent_opus"][0]["publication_id"] == "opus-fixture"


def test_douyin_creator_summary_merges_paginated_posts() -> None:
    meter = stage_b.RequestMeter()
    meter.json_documents["/aweme/v1/web/user/profile/other/"] = {
        "user": {"sec_uid": "sec-fixture", "nickname": "fixture creator"}
    }
    first_page = {
        "has_more": 1,
        "max_cursor": 9,
        "aweme_list": [
            {
                "aweme_id": "1",
                "desc": "pinned",
                "is_top": 1,
                "video": {},
            }
        ],
    }
    second_page = {
        "has_more": 0,
        "max_cursor": 0,
        "aweme_list": [
            {
                "aweme_id": "2",
                "desc": "new video",
                "video": {},
            }
        ],
    }
    meter.json_history["/aweme/v1/web/aweme/post/"] = [first_page, second_page]

    creator, publications = stage_b._douyin_publications(
        meter,
        "https://www.douyin.com/user/sec-fixture",
    )

    assert creator["post_pages_observed"] == 2
    assert creator["has_more"] is True
    assert [item["publication_id"] for item in publications] == ["1", "2"]
    assert publications[0]["pinned"] is True


def test_playlist_variant_selects_lowest_bandwidth() -> None:
    playlist = "\n".join(
        [
            "#EXTM3U",
            "#EXT-X-STREAM-INF:BANDWIDTH=900000",
            "high.m3u8",
            "#EXT-X-STREAM-INF:BANDWIDTH=200000",
            "low.m3u8",
        ]
    )

    selected = stage_b._playlist_variant(playlist, "https://fixture.invalid/master.m3u8")

    assert selected == "https://fixture.invalid/low.m3u8"


def test_request_meter_separates_business_and_auxiliary_requests() -> None:
    meter = stage_b.RequestMeter()
    business = cast(
        Request,
        SimpleNamespace(url="https://api.bilibili.com/x/fixture", resource_type="xhr"),
    )
    auxiliary = cast(
        Request,
        SimpleNamespace(url="https://data.bilibili.com/telemetry", resource_type="fetch"),
    )

    meter.request(business)
    meter.request(auxiliary)

    assert meter.business_requests == 1
    assert meter.auxiliary_requests == 1
