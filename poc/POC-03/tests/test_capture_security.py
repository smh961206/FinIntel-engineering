from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from finintel_poc03.auth import EncryptedStorageStateStore
from finintel_poc03.capture_security import (
    redact_sensitive_text,
    redact_url,
    safe_content_type,
    scope_storage_state,
)
from finintel_poc03.links import (
    LinkPolicyError,
    parse_platform_link,
)
from finintel_poc03.live_recorder import MediaRelay, MediaSource, _probe_media
from finintel_poc03.models import Platform
from finintel_poc03.stage_b2 import _load_storage_state


def test_storage_state_is_limited_to_platform_owned_domains() -> None:
    state: dict[str, Any] = {
        "cookies": [
            {"name": "SESSDATA", "value": "bili-secret", "domain": ".bilibili.com"},
            {"name": "unrelated", "value": "evil-secret", "domain": "example.com"},
            {"name": "confused", "value": "evil-secret", "domain": "bilibili.com.evil"},
            {"name": "malformed", "value": "evil-secret", "domain": "*.bilibili.com"},
        ],
        "origins": [
            {
                "origin": "https://space.bilibili.com",
                "localStorage": [{"name": "session", "value": "bili-secret"}],
            },
            {
                "origin": "https://example.com",
                "localStorage": [{"name": "session", "value": "evil-secret"}],
            },
            {
                "origin": "http://live.bilibili.com",
                "localStorage": [{"name": "session", "value": "evil-secret"}],
            },
        ],
    }

    scoped = scope_storage_state(Platform.BILIBILI, state)

    assert scoped.accepted_cookies == 1
    assert scoped.dropped_cookies == 3
    assert scoped.accepted_origins == 1
    assert scoped.dropped_origins == 2
    assert scoped.state["cookies"][0]["domain"] == ".bilibili.com"
    assert scoped.state["origins"][0]["origin"] == "https://space.bilibili.com"
    serialized = json.dumps(scoped.state)
    assert "evil-secret" not in serialized
    assert "evil-secret" not in repr(scoped)
    assert "bili-secret" not in repr(scoped)
    assert len(state["cookies"]) == 4
    assert state["cookies"][1]["value"] == "evil-secret"


def test_douyin_session_scope_accepts_platform_subdomains_only() -> None:
    scoped = scope_storage_state(
        Platform.DOUYIN,
        {
            "cookies": [
                {"name": "sessionid", "value": "secret", "domain": ".douyin.com"},
                {"name": "visitor", "value": "secret", "domain": "iesdouyin.com"},
                {"name": "wrong", "value": "secret", "domain": "douyin.com.evil"},
            ],
            "origins": [],
        },
    )

    assert [cookie["name"] for cookie in scoped.state["cookies"]] == [
        "sessionid",
        "visitor",
    ]
    assert scoped.has_platform_state is True


def test_session_scope_with_only_third_party_records_is_empty() -> None:
    scoped = scope_storage_state(
        Platform.DOUYIN,
        {
            "cookies": [{"name": "sessionid", "value": "secret", "domain": "example.com"}],
            "origins": [{"origin": "https://example.com", "localStorage": []}],
        },
    )

    assert scoped.has_platform_state is False
    assert scoped.state == {"cookies": [], "origins": []}


def test_encrypted_session_restore_is_scoped_before_browser_use(tmp_path: Path) -> None:
    key_file = tmp_path / "session.key"
    key_file.write_bytes(b"k" * 32)
    EncryptedStorageStateStore(
        root=tmp_path / "sessions",
        platform=Platform.DOUYIN,
        credential_id="credential-1",
        key_id="poc03-stage-b-v1",
        key=key_file.read_bytes(),
    ).save(
        {
            "cookies": [
                {"name": "sessionid", "value": "douyin-secret", "domain": ".douyin.com"},
                {"name": "unrelated", "value": "other-secret", "domain": "example.com"},
            ],
            "origins": [
                {
                    "origin": "https://www.douyin.com",
                    "localStorage": [{"name": "session", "value": "douyin-secret"}],
                },
                {
                    "origin": "https://example.com",
                    "localStorage": [{"name": "session", "value": "other-secret"}],
                },
            ],
        }
    )

    restored = _load_storage_state(
        platform=Platform.DOUYIN,
        state_dir=tmp_path / "sessions",
        key_file=key_file,
        credential_id="credential-1",
    )

    assert [cookie["name"] for cookie in restored["cookies"]] == ["sessionid"]
    assert [origin["origin"] for origin in restored["origins"]] == ["https://www.douyin.com"]


def test_redaction_removes_url_paths_queries_and_credential_values() -> None:
    message = (
        "navigation failed at https://live.douyin.com/123?sig=top-secret "
        "Cookie: sessionid=cookie-secret; token=another-secret"
    )

    redacted = redact_sensitive_text(message)

    assert redacted.startswith("navigation failed at https://live.douyin.com/<redacted>")
    assert "top-secret" not in redacted
    assert "cookie-secret" not in redacted
    assert "another-secret" not in redacted
    assert "<redacted>" in redacted
    assert redact_url("https://www.bilibili.com/video/BV1?token=secret") == (
        "https://www.bilibili.com/<redacted>"
    )
    assert redact_url("file:///etc/passwd") == "<redacted-url>"


def test_media_content_type_cannot_inject_headers() -> None:
    assert safe_content_type("Video/X-FLV; charset=binary") == "video/x-flv"
    assert safe_content_type("video/mp2t") == "video/mp2t"
    assert (
        safe_content_type("video/x-flv\r\nSet-Cookie: secret=value") == "application/octet-stream"
    )
    assert safe_content_type("../evil") == "application/octet-stream"


def test_hls_intermediate_names_are_generated_and_use_safe_suffixes() -> None:
    relay = MediaRelay(
        MediaSource(
            remote_url="https://media.example/master.m3u8",
            referer="https://live.example/room",
        )
    )

    script_name = relay._register_hls_resource(
        "https://media.example/../private/not-media.sh?token=secret"
    )

    assert script_name.startswith(f"/{relay.token}/")
    assert script_name.endswith(".bin")
    assert ".." not in script_name
    assert "not-media" not in script_name
    assert "secret" not in script_name


@pytest.mark.skipif(
    shutil.which("ffprobe") is None or shutil.which("ffmpeg") is None,
    reason="FFmpeg unavailable",
)
def test_malformed_media_fails_probe_and_decode(tmp_path: Path) -> None:
    malicious = tmp_path / "video-00000.mkv"
    malicious.write_bytes(b"<html>not media</html>" * 100)

    result = _probe_media(malicious, tmp_path / "probe")

    assert result["probe_exit_code"] != 0
    assert result["packet_probe_exit_code"] != 0
    assert result["decode_exit_code"] != 0
    assert result["video_codec"] is None


def test_link_parser_rejects_malformed_ports_and_control_characters() -> None:
    for url in (
        "https://www.bilibili.com:not-a-port/video/BV1",
        "https://www.bilibili.com/video/BV1\r\nHost: example.com",
        f"https://www.bilibili.com/video/{'A' * 2100}",
    ):
        with pytest.raises(LinkPolicyError):
            parse_platform_link(Platform.BILIBILI, url)
