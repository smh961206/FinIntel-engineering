"""从同平台主页提取账号；短链须经匿名出口核验跳转。"""

import re
from urllib.parse import urlsplit

from finintel.auth.platform_credentials import Platform

_SHORT = {"bilibili": "b23.tv", "douyin": "v.douyin.com"}
_PROFILE = {
    "bilibili": re.compile(r"(?:space\.bilibili\.com/|m\.bilibili\.com/space/)([1-9][0-9]*)/?"),
    "douyin": re.compile(r"(?:(?:www|m)\.)?douyin\.com/user/([A-Za-z0-9_-]+)/?"),
}


def profile_target(platform: Platform, url: str) -> str | None:
    """仅官方短链返回 None，非法输入直接拒绝。"""
    if (
        url.startswith("https://")
        and len(url) <= 512
        and "\\" not in url
        and all(c.isprintable() and not c.isspace() for c in url)
    ):
        parts = urlsplit(url)
        if parts.netloc == _SHORT[platform] and re.fullmatch(r"/[A-Za-z0-9_-]+/?", parts.path):
            return None
        match = _PROFILE[platform].fullmatch(parts.netloc + parts.path)
        if match:
            return match[1]
    raise ValueError("请使用对应平台的博主主页或官方分享短链")


def profile_id(platform: Platform, url: str) -> str:
    result = profile_target(platform, url)
    if result is None:
        raise ValueError("分享短链未解析为主页")
    return result
