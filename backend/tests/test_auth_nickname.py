from unittest.mock import Mock

import pytest

from finintel.auth.channel import Credential
from finintel.auth.nickname import VerifiedNickname, mask_nickname
from finintel.auth.platform_credentials import PlatformCredentialStore


@pytest.mark.parametrize(
    ("raw", "masked"),
    [
        (" 小明明 ", "小***明"),
        ("小明", "小***"),
        ("明", "***"),
        ("", None),
        ("小\n明", None),
        ("a\u202eb", None),
        (123, None),
        (None, None),
    ],
)
def test_mask(raw: object, masked: str | None) -> None:
    assert mask_nickname(raw) == masked


def test_cache_is_bound_to_platform_and_ciphertext() -> None:
    store = PlatformCredentialStore(Mock(), Mock(), "local")
    store._remember("bilibili", b"one", VerifiedNickname("小***明"))
    assert store.display_name("bilibili", b"one") == "小***明"
    assert store.display_name("bilibili", b"two") is None
    assert store.display_name("douyin", b"one") is None
    store._remember("bilibili", b"one", None)
    assert store.display_name("bilibili", b"one") is None


def test_channel_rejects_raw_nickname() -> None:
    with pytest.raises(ValueError, match="display_name"):
        Credential(
            platform="douyin",
            state="valid",
            checked_at=None,
            display_name="小明明",
            reusable=True,
            requires_scan=False,
            error_code=None,
        )
