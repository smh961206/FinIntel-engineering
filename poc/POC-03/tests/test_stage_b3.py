from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, cast

import pytest
from finintel_poc03 import stage_b3
from finintel_poc03.auth import EncryptedStorageStateStore
from finintel_poc03.models import ErrorCode, Platform, PlatformError
from finintel_poc03.platform_session import SessionResult, SessionSource, SessionStateStatus
from finintel_poc03.stage_b import RequestMeter
from finintel_poc03.stage_b3 import (
    COLLECTION_MODES,
    StageB3Run,
    collect_bilibili_publications,
    extract_bilibili_publications,
    extract_douyin_publications,
    run_stage_b3,
)
from playwright.sync_api import BrowserContext, Page, Response


def _douyin_post(*items: dict[str, object], cursor: int = 100) -> dict[str, object]:
    return {
        "aweme_list": list(items),
        "has_more": 1,
        "max_cursor": cursor,
    }


def test_stage_b3_separates_target_status_from_acceptance_status() -> None:
    target_status, acceptance_status = stage_b3._target_and_acceptance_status(
        True,
        target_evidence={
            "publication_list": True,
            "content_detail": True,
        },
        acceptance_evidence={
            "publication_list": True,
            "video_detail": True,
            "new_image_text_discovered": False,
            "image_text_detail": False,
        },
    )

    assert target_status == "PASS"
    assert acceptance_status == "PARTIAL_PASS"


def test_stage_b3_identity_mismatch_fails_both_status_scopes() -> None:
    target_status, acceptance_status = stage_b3._target_and_acceptance_status(
        False,
        target_evidence={"publication_list": True},
        acceptance_evidence={"publication_list": True},
    )

    assert target_status == "FAIL"
    assert acceptance_status == "FAIL"


def test_extract_douyin_publications_deduplicates_and_classifies() -> None:
    meter = RequestMeter()
    video = {
        "aweme_id": "video-1",
        "desc": "video",
        "create_time": 3,
        "aweme_type": 0,
        "video": {"duration": 1_000},
        "is_top": True,
    }
    image_text = {
        "aweme_id": "image-1",
        "desc": "images",
        "create_time": 2,
        "aweme_type": 68,
        "images": [{"uri": "image"}],
    }
    image_type_only = {
        "aweme_id": "image-2",
        "desc": "image type only",
        "create_time": 1,
        "aweme_type": 2,
        "media_type": 2,
    }
    meter.json_history["/aweme/v1/web/aweme/post/"] = [
        _douyin_post(video, image_text, image_type_only, cursor=100),
        _douyin_post(video, cursor=50),
        _douyin_post(video, cursor=25),
    ]
    meter.json_documents["/aweme/v1/web/user/profile/other/"] = {
        "user": {
            "sec_uid": "creator",
            "nickname": "creator label",
        }
    }

    result = extract_douyin_publications(
        meter,
        "https://www.douyin.com/user/creator",
    )

    assert result["platform_creator_id"] == "creator"
    assert [item["publication_id"] for item in result["publications"]] == [
        "video-1",
        "image-1",
        "image-2",
    ]
    assert result["publications"][0]["kind"] == "VIDEO"
    assert result["publications"][1]["kind"] == "IMAGE_TEXT"
    assert result["publications"][2]["kind"] == "IMAGE_TEXT"
    assert result["pagination"]["observed_page_count"] == 3
    assert result["pagination"]["distinct_cursor_count"] == 3
    assert result["pagination"]["cursor_observed"] is True
    assert result["pagination"]["has_more_observed"] is True


def test_extract_bilibili_publications_preserves_pages_and_kinds() -> None:
    meter = RequestMeter()
    meter.json_history["/x/space/wbi/arc/search"] = [
        {
            "data": {
                "page": {"pn": 1, "has_more": 1, "next": 2},
                "list": {
                    "vlist": [
                        {"bvid": "BV1", "title": "video", "created": 2},
                        {"bvid": "BV2", "title": "pinned", "created": 1},
                    ]
                },
            }
        }
    ]
    opus_feed = {
        "data": {
            "items": [
                _bilibili_opus_feed_item(
                    "opus-article",
                    {
                        "type": "MAJOR_TYPE_ARTICLE",
                        "article": {"id": 42, "title": "article"},
                    },
                    created=3,
                )
            ]
        }
    }
    meter.json_history["/x/polymer/web-dynamic/v1/opus/feed/space"] = [opus_feed]
    meter.json_documents.update(
        {
            "/x/space/wbi/acc/info": {"data": {"mid": 10, "name": "creator"}},
            "/x/space/navnum": {"data": {"video": 2, "article": 1, "dynamic": 0}},
            "/x/space/wbi/arc/search": meter.json_history["/x/space/wbi/arc/search"][0],
            "/x/polymer/web-dynamic/v1/opus/feed/space": opus_feed,
        }
    )

    result = extract_bilibili_publications(meter)

    assert result["platform_creator_id"] == "10"
    assert [item["kind"] for item in result["publications"]] == [
        "VIDEO",
        "VIDEO",
        "IMAGE_TEXT",
    ]
    assert result["pagination"]["observed_page_count"] == 2
    assert result["pagination"]["cursor_observed"] is True
    assert result["pagination"]["sources"]["submission_video"]["observed_page_count"] == 1
    assert result["pagination"]["sources"]["submission_opus"]["observed_page_count"] == 1


def test_bilibili_opus_feed_uses_major_type_for_classification() -> None:
    items = [
        _bilibili_opus_feed_item(
            "draw-1",
            {
                "type": "MAJOR_TYPE_DRAW",
                "draw": {"items": [{"src": "https://i0.hdslb.com/a.jpg"}]},
            },
        ),
        _bilibili_opus_feed_item(
            "opus-1",
            {
                "type": "MAJOR_TYPE_OPUS",
                "opus": {
                    "summary": {"text": "opus"},
                    "pics": [{"url": "https://i0.hdslb.com/b.jpg"}],
                },
            },
        ),
        _bilibili_opus_feed_item(
            "article-1",
            {
                "type": "MAJOR_TYPE_ARTICLE",
                "article": {"id": 42, "title": "article"},
            },
        ),
    ]

    records = [stage_b3._bilibili_opus_feed_publication(item, "8739477") for item in items]

    assert [record["kind"] for record in records if record is not None] == [
        "IMAGE_TEXT",
        "IMAGE_TEXT",
        "IMAGE_TEXT",
    ]
    assert [record["source_major_type"] for record in records if record is not None] == [
        "MAJOR_TYPE_DRAW",
        "MAJOR_TYPE_OPUS",
        "MAJOR_TYPE_ARTICLE",
    ]
    article_record = records[2]
    assert article_record is not None
    assert article_record["publication_id"] == "article-1"
    assert article_record["legacy_article_id"] == "42"
    assert article_record["canonical_url"] == "https://www.bilibili.com/opus/article-1"


def test_bilibili_article_html_is_safely_reduced_to_text_and_images() -> None:
    text, images = stage_b3._parse_bilibili_article_html(
        """
        <article>
          <h1>标题</h1>
          <p>第一段 &amp; 数字 12%</p>
          <script>do_not_execute()</script>
          <p>第二段<img src="https://i0.hdslb.com/a.jpg"></p>
        </article>
        """
    )

    assert text == "标题\n第一段 & 数字 12%\n第二段"
    assert images == ["https://i0.hdslb.com/a.jpg"]
    assert "do_not_execute" not in text


def test_bilibili_article_detail_uses_first_party_view_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_get_json(
        context: BrowserContext,
        url: str,
        *,
        headers: dict[str, str],
    ) -> tuple[dict[str, Any], int]:
        assert context is not None
        assert url.startswith(stage_b3.BILIBILI_ARTICLE_VIEW_API)
        assert "id=42" in url
        assert headers["Referer"] == "https://www.bilibili.com/read/cv42"
        return (
            {
                "code": 0,
                "data": {
                    "id": "42",
                    "title": "article title",
                    "content": "<p>正文</p><img src='https://i0.hdslb.com/b.jpg'>",
                    "image_urls": ["//i0.hdslb.com/b.jpg"],
                },
            },
            1,
        )

    monkeypatch.setattr(stage_b3, "_get_json", fake_get_json)
    record = stage_b3._bilibili_content_record(
        cast(BrowserContext, object()),
        {
            "publication_id": "42",
            "kind": "ARTICLE",
            "title": "listing title",
            "canonical_url": "https://www.bilibili.com/read/cv42",
        },
    )

    assert record["title"] == "article title"
    assert record["body_text_excerpt"] == "正文"
    assert record["image_count"] == 1
    assert record["image_hosts"] == ["i0.hdslb.com"]
    assert record["article_api_schema_observed"] is True
    assert record["kind"] == "IMAGE_TEXT"
    assert record["unified_kind"] == "BILIBILI_LEGACY_ARTICLE_IMAGE_TEXT"


@pytest.mark.parametrize(
    ("opus_type", "content_form"),
    [(1, "ARTICLE_OPUS"), (0, "IMAGE_TEXT_OPUS")],
)
def test_bilibili_opus_detail_api_normalizes_type_and_preserves_image_order(
    opus_type: int,
    content_form: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opus_id = "1036347188778631187"
    requested_url = f"https://www.bilibili.com/opus/{opus_id}"
    detail = {
        "id_str": opus_id,
        "type": opus_type,
        "basic": {"title": "fallback title"},
        "modules": [
            {
                "module_type": "MODULE_TYPE_TITLE",
                "module_title": {"text": "Opus title"},
            },
            {
                "module_type": "MODULE_TYPE_AUTHOR",
                "module_author": {
                    "mid": "2137589551",
                    "name": "target creator",
                    "pub_ts": 1_796_000_000,
                },
            },
            {
                "module_type": "MODULE_TYPE_CONTENT",
                "module_content": {
                    "paragraphs": [
                        {
                            "text": {
                                "nodes": [
                                    {"word": {"words": "第一段"}},
                                    {"rich": {"orig_text": "正文"}},
                                ]
                            }
                        },
                        {
                            "text": {"nodes": [{"word": {"words": "第二段"}}]},
                            "pic": {
                                "pics": [
                                    {"url": "https://i0.hdslb.com/1.jpg"},
                                    {"url": "https://i1.hdslb.com/2.jpg"},
                                ]
                            },
                        },
                    ]
                },
            },
        ],
    }

    def fake_get_json(
        context: BrowserContext,
        url: str,
        *,
        headers: dict[str, str],
    ) -> tuple[dict[str, Any], int]:
        assert context is not None
        assert url.startswith(stage_b3.BILIBILI_OPUS_DETAIL_API)
        assert f"id={opus_id}" in url
        assert "htmlNewStyle" in url
        assert headers["Referer"] == requested_url
        return {"code": 0, "data": {"item": detail}}, 1

    monkeypatch.setattr(stage_b3, "_get_json", fake_get_json)
    record = stage_b3._bilibili_opus_record(
        cast(BrowserContext, object()),
        opus_id,
        canonical_url=requested_url,
    )

    assert record["publication_id"] == opus_id
    assert record["kind"] == "IMAGE_TEXT"
    assert record["unified_kind"] == "BILIBILI_OPUS_IMAGE_TEXT"
    assert record["opus_content_form"] == content_form
    assert record["title"] == "Opus title"
    assert record["body_text_excerpt"] == "第一段正文\n第二段"
    assert record["paragraph_count"] == 2
    assert record["image_count"] == 2
    assert record["image_hosts"] == ["i0.hdslb.com", "i1.hdslb.com"]
    assert record["author"]["mid"] == "2137589551"
    assert record["detail_status"] == "OPUS_DETAIL_API"


def test_manual_content_failure_is_isolated_and_author_mismatch_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target_url = "https://space.bilibili.com/2137589551"
    urls = (
        "https://www.bilibili.com/opus/111",
        "https://www.bilibili.com/opus/222",
        "https://www.bilibili.com/opus/333",
    )

    def fake_opus(
        context: BrowserContext,
        opus_id: str,
        *,
        canonical_url: str,
    ) -> dict[str, Any]:
        assert context is not None
        if opus_id == "111":
            raise RuntimeError("upstream payload changed")
        mid = "different-creator" if opus_id == "222" else "2137589551"
        return {
            "publication_id": opus_id,
            "kind": "IMAGE_TEXT",
            "body_text_length": 2,
            "image_count": 1,
            "author": {"mid": mid},
            "canonical_url": canonical_url,
        }

    class FakeContext:
        pass

    monkeypatch.setattr(stage_b3, "_bilibili_opus_record", fake_opus)
    records = stage_b3._manual_content_records(
        Platform.BILIBILI,
        cast(BrowserContext, FakeContext()),
        target_url,
        urls,
    )

    assert [item["status"] for item in records] == ["FAILED", "FAILED", "COMPLETED"]
    assert records[0]["error"]["code"] == ErrorCode.SCHEMA_CHANGED.value
    assert records[1]["error"]["code"] == ErrorCode.TARGET_MISMATCH.value
    assert records[2]["publication_id"] == "333"


def test_bilibili_collection_uses_submission_video_and_opus_feeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = iter(
        [
            (
                {
                    "code": 0,
                    "data": {
                        "wbi_img": {
                            "img_url": "https://i0.hdslb.com/bfs/wbi/" + "a" * 64 + ".png",
                            "sub_url": "https://i0.hdslb.com/bfs/wbi/" + "b" * 64 + ".png",
                        }
                    },
                },
                0,
            ),
            (
                {
                    "code": 0,
                    "data": {
                        "page": {"pn": 1, "ps": 5, "count": 3},
                        "list": {
                            "vlist": [
                                {
                                    "bvid": "BV1",
                                    "title": "video",
                                    "created": 100,
                                    "author": "creator",
                                    "mid": 8739477,
                                    "pic": "https://i0.hdslb.com/cover.jpg?token=secret",
                                },
                                {
                                    "bvid": "BV2",
                                    "title": "second",
                                    "created": 90,
                                    "author": "creator",
                                    "mid": 8739477,
                                },
                                {
                                    "bvid": "BV3",
                                    "title": "third",
                                    "created": 80,
                                    "author": "creator",
                                    "mid": 8739477,
                                },
                            ]
                        },
                    },
                },
                0,
            ),
            (
                {
                    "code": 0,
                    "data": {
                        "items": [
                            _bilibili_opus_feed_item(
                                "opus-image",
                                {
                                    "type": "MAJOR_TYPE_OPUS",
                                    "opus": {
                                        "title": "daily",
                                        "summary": {"text": "image text body"},
                                        "pics": [{"url": "https://i0.hdslb.com/a.jpg"}],
                                    },
                                },
                                created=95,
                            ),
                            _bilibili_opus_feed_item(
                                "opus-article",
                                {
                                    "type": "MAJOR_TYPE_ARTICLE",
                                    "article": {
                                        "id": 42,
                                        "title": "article",
                                        "desc": "article body",
                                    },
                                },
                                created=85,
                            ),
                        ],
                        "has_more": True,
                    },
                },
                0,
            ),
            (
                {
                    "code": 0,
                    "data": {
                        "items": [
                            _bilibili_opus_feed_item(
                                "older-opus",
                                {
                                    "type": "MAJOR_TYPE_DRAW",
                                    "draw": {"items": [{"src": "https://i0.hdslb.com/old.jpg"}]},
                                },
                                created=70,
                            )
                        ],
                        "has_more": False,
                    },
                },
                0,
            ),
        ]
    )
    calls: list[str] = []

    def fake_get_json(
        context: BrowserContext,
        url: str,
        *,
        headers: dict[str, str],
    ) -> tuple[dict[str, Any], int]:
        assert context is not None
        if not url.startswith(stage_b3.BILIBILI_NAV_API):
            assert headers["Origin"] == "https://space.bilibili.com"
        calls.append(url)
        return next(responses)

    monkeypatch.setattr(stage_b3, "_get_json", fake_get_json)

    result = collect_bilibili_publications(
        cast(BrowserContext, object()),
        "https://space.bilibili.com/8739477",
    )

    assert calls[0].startswith(stage_b3.BILIBILI_NAV_API)
    assert calls[1].startswith(stage_b3.BILIBILI_ARC_SEARCH_API)
    assert "mid=8739477" in calls[1]
    assert "pn=1" in calls[1]
    assert "ps=5" in calls[1]
    assert "wts=" in calls[1]
    assert "w_rid=" in calls[1]
    assert calls[2].startswith(stage_b3.BILIBILI_OPUS_FEED_API)
    assert "host_mid=8739477" in calls[2]
    assert "offset=opus-article" in calls[3]
    assert all("/feed/space" not in url or "/opus/feed/space" in url for url in calls)
    assert result["platform_creator_id"] == "8739477"
    assert result["pagination"]["observed_page_count"] == 3
    assert result["collection_mode"] == COLLECTION_MODES[Platform.BILIBILI]
    assert [item["kind"] for item in result["publications"]] == [
        "VIDEO",
        "IMAGE_TEXT",
        "VIDEO",
        "IMAGE_TEXT",
        "VIDEO",
    ]
    assert result["publications"][0]["canonical_url"] == "https://www.bilibili.com/video/BV1"
    assert result["publications"][0]["image_hosts"] == ["i0.hdslb.com"]
    assert "token=secret" not in json.dumps(result)
    assert result["recent_image_text"]["publication_id"] == "opus-image"
    assert "older-opus" not in {item["publication_id"] for item in result["publications"]}
    assert result["endpoint_paths"] == [
        "/x/space/wbi/arc/search",
        "/x/polymer/web-dynamic/v1/opus/feed/space",
    ]


def test_bilibili_video_pagination_continues_after_five_unique_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def video_page(prefix: str, start: int, page: int, count: int) -> dict[str, Any]:
        return {
            "code": 0,
            "data": {
                "page": {"pn": page, "ps": 5, "count": count},
                "list": {
                    "vlist": [
                        {
                            "bvid": f"{prefix}{index}",
                            "title": f"video {index}",
                            "created": start - index,
                            "author": "creator",
                            "mid": 8739477,
                        }
                        for index in range(5)
                    ]
                },
            },
        }

    responses = iter(
        [
            (
                {
                    "code": 0,
                    "data": {
                        "wbi_img": {
                            "img_url": "https://i0.hdslb.com/bfs/wbi/" + "a" * 64 + ".png",
                            "sub_url": "https://i0.hdslb.com/bfs/wbi/" + "b" * 64 + ".png",
                        }
                    },
                },
                0,
            ),
            (video_page("P1-", 100, 1, 10), 0),
            (video_page("P2-", 90, 2, 10), 0),
            ({"code": 0, "data": {"items": [], "has_more": False}}, 0),
        ]
    )
    calls: list[str] = []

    def fake_get_json(
        context: BrowserContext,
        url: str,
        *,
        headers: dict[str, str],
    ) -> tuple[dict[str, Any], int]:
        assert context is not None
        if not url.startswith(stage_b3.BILIBILI_NAV_API):
            assert headers["Origin"] == "https://space.bilibili.com"
        calls.append(url)
        return next(responses)

    monkeypatch.setattr(stage_b3, "_get_json", fake_get_json)
    result = collect_bilibili_publications(
        cast(BrowserContext, object()),
        "https://space.bilibili.com/8739477",
    )

    video_calls = [url for url in calls if stage_b3.BILIBILI_ARC_SEARCH_API in url]
    assert len(video_calls) == 2
    assert "pn=1" in video_calls[0]
    assert "pn=2" in video_calls[1]
    assert len(result["pagination"]["sources"]["submission_video"]["pages"]) == 2
    assert len(result["publications"]) == 5


def test_wbi_query_uses_browser_compatible_percent_encoding() -> None:
    query = stage_b3._signed_wbi_query(
        {"mid": "1", "keyword": "a b"},
        img_url="https://i0.hdslb.com/bfs/wbi/" + "a" * 64 + ".png",
        sub_url="https://i0.hdslb.com/bfs/wbi/" + "b" * 64 + ".png",
        timestamp=1_700_000_000,
    )

    assert "keyword=a%20b" in query
    assert "keyword=a+b" not in query
    assert "wts=1700000000" in query
    assert "w_rid=" in query


def test_active_poc_bilibili_code_has_no_space_dynamic_feed_endpoint() -> None:
    package_root = Path(__file__).resolve().parents[1] / "finintel_poc03"

    for name in ("stage_b.py", "stage_b3.py"):
        source = (package_root / name).read_text(encoding="utf-8")
        assert "/x/polymer/web-dynamic/v1/feed/space" not in source


def test_stage_b3_requires_encrypted_storage_state_reuse(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "sessions"
    key_file = tmp_path / "poc03-douyin.key"
    key = bytes(range(32))
    key_file.write_bytes(key)
    EncryptedStorageStateStore(
        root=state_dir,
        platform=Platform.DOUYIN,
        credential_id="credential-1",
        key_id="poc03-stage-b-v1",
        key=key,
    ).save({"cookies": [{"name": "sessionid", "value": "secret", "domain": ".douyin.com"}]})
    restored: list[dict[str, Any]] = []
    run = StageB3Run(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/target",
        credential_id="credential-1",
        state_dir=state_dir,
        key_file=key_file,
        output_dir=tmp_path / "output",
        approval_reference="offline-test",
    )

    class Playwright:
        def __enter__(self) -> object:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    class Browser:
        def close(self) -> None:
            return None

    def fake_run(
        browser: Browser,
        current: StageB3Run,
        storage_state: dict[str, Any],
    ) -> dict[str, Any]:
        assert current == run
        restored.append(storage_state)
        return {"status": "COMPLETED"}

    monkeypatch.setattr(stage_b3, "sync_playwright", lambda: Playwright())
    monkeypatch.setattr(stage_b3, "_launch_browser", lambda playwright: Browser())
    monkeypatch.setattr(stage_b3, "_run_douyin", fake_run)
    monkeypatch.setattr(
        stage_b3,
        "_auth_preflight",
        lambda **_kwargs: {"status": "VALID", "platform": "douyin"},
    )

    result_path = run_stage_b3(run)

    assert restored[0]["cookies"][0]["name"] == "sessionid"
    assert result_path.read_text(encoding="utf-8").find("secret") == -1
    assert (
        json.loads(result_path.read_text(encoding="utf-8"))["auth_preflight"]["status"] == "VALID"
    )


def test_stage_b3_auto_login_bootstrap_supplies_validation_and_qr_callbacks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = StageB3Run(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/target",
        credential_id="credential-1",
        state_dir=tmp_path / "sessions",
        key_file=tmp_path / "douyin.key",
        output_dir=tmp_path / "output",
        approval_reference="offline-test",
        auto_login=True,
    )
    observed: dict[str, Any] = {}

    def fake_ensure(
        _login_run: Any,
        *,
        validate: Any,
        authorize_with_qr: Any,
    ) -> SessionResult:
        observed["validate"] = validate
        observed["authorize_with_qr"] = authorize_with_qr
        return SessionResult(
            storage_state={"cookies": []},
            auth={"status": "VALID", "platform": "douyin"},
            source=SessionSource.QR_SCAN,
            initial_state_status=SessionStateStatus.MISSING,
            state_path=tmp_path / "state.enc",
        )

    monkeypatch.setattr(stage_b3, "ensure_authorized_session", fake_ensure)

    storage_state, auth, evidence = stage_b3._ensure_stage_b3_session(run)

    assert storage_state == {"cookies": []}
    assert auth["status"] == "VALID"
    assert callable(observed["validate"])
    assert callable(observed["authorize_with_qr"])
    assert evidence["auth_source"] == "QR_SCAN"


def test_douyin_interception_accepts_only_exact_publication_paths() -> None:
    meter = RequestMeter()

    def response(url: str, payload: dict[str, Any]) -> Response:
        return cast(
            Response,
            SimpleNamespace(
                status=200,
                url=url,
                headers={"content-type": "application/json; charset=utf-8"},
                request=SimpleNamespace(resource_type="xhr", url=url),
                json=lambda: payload,
            ),
        )

    meter.response(
        response(
            "https://www.douyin.com/aweme/v1/web/aweme/post/not-exact",
            {"aweme_list": [{"aweme_id": "ignored"}]},
        )
    )
    meter.response(
        response(
            "https://www.douyin.com/aweme/v1/web/aweme/post/?sec_user_id=target",
            {"aweme_list": [{"aweme_id": "accepted"}]},
        )
    )

    assert "/aweme/v1/web/aweme/post/not-exact" not in meter.json_history
    assert (
        meter.json_history["/aweme/v1/web/aweme/post/"][0]["aweme_list"][0]["aweme_id"]
        == "accepted"
    )


def test_douyin_detail_routes_by_content_kind() -> None:
    assert stage_b3._douyin_detail_route("VIDEO") == "video"
    assert stage_b3._douyin_detail_route("IMAGE_TEXT") == "note"
    assert stage_b3._douyin_detail_route("TEXT_POST") == "note"
    assert stage_b3._douyin_detail_route("ARTICLE") == "article"


def test_douyin_detail_selects_requested_publication_not_last_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target_sec_uid = "target-sec-uid"
    requested_id = "7715101302238306779"
    requested = {
        "aweme_id": requested_id,
        "aweme_type": 68,
        "desc": "正文",
        "author": {"sec_uid": target_sec_uid, "uid": "42"},
        "images": [
            {"uri": "1", "url_list": ["https://p1.douyinpic.com/1.jpg"]},
            {"uri": "2", "url_list": ["https://p2.douyinpic.com/2.jpg"]},
        ],
    }
    unrelated = {
        "aweme_id": "999",
        "aweme_type": 0,
        "author": {"sec_uid": "different", "uid": "99"},
        "video": {"duration": 1_000},
    }

    class FakeMeter:
        json_history: ClassVar[dict[str, list[dict[str, Any]]]] = {
            "/aweme/v1/web/aweme/detail/": [
                {"aweme_detail": requested},
                {"aweme_detail": unrelated},
            ]
        }

        def request(self, request: object) -> None:
            return None

        def response(self, response: object) -> None:
            return None

        def payload(self) -> dict[str, Any]:
            return {"business_requests": 1}

    class FakePage:
        url = f"https://www.douyin.com/note/{requested_id}"

        def on(self, event: str, handler: object) -> None:
            assert event in {"request", "response"}
            assert callable(handler)

        def goto(self, url: str, **kwargs: object) -> None:
            assert url == f"https://www.douyin.com/note/{requested_id}"
            assert kwargs["wait_until"] == "domcontentloaded"

        def wait_for_timeout(self, timeout: int) -> None:
            assert timeout == 10_000

        def title(self) -> str:
            return "requested note"

        def remove_listener(self, event: str, handler: object) -> None:
            assert event in {"request", "response"}
            assert callable(handler)

    monkeypatch.setattr(stage_b3, "RequestMeter", FakeMeter)
    record = stage_b3._douyin_video_record(
        cast(Page, FakePage()),
        {"publication_id": requested_id, "kind": "IMAGE_TEXT"},
    )

    assert record["detail_aweme_id"] == requested_id
    assert record["author_sec_uid"] == target_sec_uid
    assert record["image_count"] == 2
    assert [image["index"] for image in record["images"]] == [0, 1]
    assert record["images"][0]["url_hosts"] == ["p1.douyinpic.com"]


def test_douyin_article_uses_real_title_content_and_image_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested_id = "7716529547428617946"
    detail = {
        "aweme_id": requested_id,
        "author": {"sec_uid": "target-sec-uid", "uid": "42"},
        "article_info": {
            "article_id": requested_id,
            "article_title": "文章标题",
            "article_content": json.dumps(
                {
                    "long_article_abstract": "摘要",
                    "markdown": (
                        "第一段正文\n\n第二段图片说明\n"
                        "![](https://p1.douyinpic.com/a.jpg width=1207 height=679)"
                    ),
                },
                ensure_ascii=False,
            ),
        },
    }

    class FakeMeter:
        json_history: ClassVar[dict[str, list[dict[str, Any]]]] = {
            "/aweme/v1/web/aweme/detail/": [{"aweme_detail": detail}]
        }

        def request(self, request: object) -> None:
            return None

        def response(self, response: object) -> None:
            return None

        def payload(self) -> dict[str, Any]:
            return {"business_requests": 1}

    class FakePage:
        url = f"https://www.douyin.com/article/{requested_id}"

        def on(self, event: str, handler: object) -> None:
            assert event in {"request", "response"}
            assert callable(handler)

        def goto(self, url: str, **kwargs: object) -> None:
            assert url == f"https://www.douyin.com/article/{requested_id}"
            assert kwargs["wait_until"] == "domcontentloaded"

        def wait_for_timeout(self, timeout: int) -> None:
            assert timeout == 10_000

        def title(self) -> str:
            return "requested article"

        def remove_listener(self, event: str, handler: object) -> None:
            assert event in {"request", "response"}
            assert callable(handler)

    monkeypatch.setattr(stage_b3, "RequestMeter", FakeMeter)
    record = stage_b3._douyin_video_record(
        cast(Page, FakePage()),
        {"publication_id": requested_id, "kind": "ARTICLE"},
    )

    assert record["article_title"] == "文章标题"
    assert record["article_body_text_length"] > 0
    assert record["article_body_text_excerpt"] == "第一段正文\n\n第二段图片说明"
    assert "https://" not in record["article_body_text_excerpt"]
    assert record["article_image_count"] == 1
    assert record["article_images"][0]["url_hosts"] == ["p1.douyinpic.com"]


def test_douyin_image_text_falls_back_to_exact_ssr_aweme_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested_id = "7715101302238306779"
    aweme = {
        "awemeId": requested_id,
        "aweme": {
            "detail": {
                "awemeId": requested_id,
                "awemeType": 68,
                "desc": "图文正文",
                "authorInfo": {
                    "secUid": "target-sec-uid",
                    "uid": "42",
                },
                "images": [
                    {
                        "uri": "image-1",
                        "width": 1080,
                        "height": 1440,
                        "urlList": ["https://p1.douyinpic.com/1.jpg"],
                    }
                ],
            }
        },
    }
    flight = f'7:["$","$L9",null,{json.dumps(aweme, ensure_ascii=False)}]'
    script = "self.__pace_f.push([1," + json.dumps(flight, ensure_ascii=False) + "])"

    class FakeMeter:
        json_history: ClassVar[dict[str, list[dict[str, Any]]]] = {
            "/aweme/v1/web/aweme/detail/": []
        }

        def request(self, request: object) -> None:
            return None

        def response(self, response: object) -> None:
            return None

        def payload(self) -> dict[str, Any]:
            return {"business_requests": 0}

    class FakePage:
        url = f"https://www.douyin.com/note/{requested_id}"

        def on(self, event: str, handler: object) -> None:
            assert event in {"request", "response"}
            assert callable(handler)

        def goto(self, url: str, **kwargs: object) -> None:
            assert url == f"https://www.douyin.com/note/{requested_id}"
            assert kwargs["wait_until"] == "domcontentloaded"

        def wait_for_timeout(self, timeout: int) -> None:
            assert timeout == 10_000

        def eval_on_selector_all(self, selector: str, expression: str) -> list[str]:
            assert selector == "script"
            assert "textContent" in expression
            return [script, "unrelated"]

        def title(self) -> str:
            return "requested note"

        def remove_listener(self, event: str, handler: object) -> None:
            assert event in {"request", "response"}
            assert callable(handler)

    monkeypatch.setattr(stage_b3, "RequestMeter", FakeMeter)
    record = stage_b3._douyin_video_record(
        cast(Page, FakePage()),
        {"publication_id": requested_id, "kind": "IMAGE_TEXT"},
    )

    assert record["detail_status"] == "BROWSER_SSR_PACE_JSON"
    assert record["detail_aweme_id"] == requested_id
    assert record["author_sec_uid"] == "target-sec-uid"
    assert record["image_count"] == 1
    assert record["images"][0]["url_hosts"] == ["p1.douyinpic.com"]


def test_stage_b3_auth_failure_writes_unknown_provider_evidence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "sessions"
    key_file = tmp_path / "poc03-bilibili.key"
    key = bytes(range(32))
    key_file.write_bytes(key)
    EncryptedStorageStateStore(
        root=state_dir,
        platform=Platform.BILIBILI,
        credential_id="credential-1",
        key_id="poc03-stage-b-v1",
        key=key,
    ).save(
        {
            "cookies": [{"name": "SESSDATA", "value": "reused", "domain": ".bilibili.com"}],
            "origins": [],
        }
    )
    run = StageB3Run(
        platform=Platform.BILIBILI,
        target_url="https://space.bilibili.com/8739477",
        credential_id="credential-1",
        state_dir=state_dir,
        key_file=key_file,
        output_dir=tmp_path / "output",
        approval_reference="offline-test",
    )

    def expired(**_kwargs: object) -> dict[str, Any]:
        raise PlatformError(
            ErrorCode.AUTH_EXPIRED,
            "expired",
            retryable=False,
        )

    monkeypatch.setattr(stage_b3, "_auth_preflight", expired)
    path = run_stage_b3(run)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["status"] == "AUTH_EXPIRED"
    assert payload["provider_state"] == "UNKNOWN"
    assert payload["requires_rescan"] is True


def _bilibili_opus_feed_item(
    opus_id: str,
    major: dict[str, Any],
    *,
    created: int = 1_796_000_000,
) -> dict[str, Any]:
    return {
        "opus_id": opus_id,
        "id_str": opus_id,
        "type": (
            "DYNAMIC_TYPE_ARTICLE"
            if major.get("type") == "MAJOR_TYPE_ARTICLE"
            else "DYNAMIC_TYPE_DRAW"
        ),
        "modules": {
            "module_author": {
                "mid": 8739477,
                "name": "fixture creator",
                "pub_ts": created,
            },
            "module_dynamic": {"major": major},
        },
    }
