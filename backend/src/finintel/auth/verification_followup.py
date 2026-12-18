"""本人验证后的原生请求。摘要仅覆盖主机和静态路径，不含查询或票据。"""

import hashlib
import json
import re
from urllib.parse import urlsplit

from finintel.auth.platform_credentials import Platform

CSRF_HEADER = "x-tt-passport-csrf-token"
CREDENTIAL_HEADERS = frozenset({"cookie", "authorization", "proxy-authorization"})
ORIGIN = "https://www.douyin.com"
FORM = "2dcd4da8746647d1a54d963a1693d4fbf56f2a73af484f85a59818e602935ead"
SCRIPTS = {
    "4a7594c84241f69cc53902a9defd3135090c0d3463860ae53fac8b6a7d6bcd62": (
        "80a82fbe27a158fc2c490f2ff7d713d00fa21223d6ce1b3b39e88392ab514fdf"
    ),
    "fd273132d3e6347f65ca89495bceb0e1c90354774e3bc43fc80c1c7be6f99fc7": (
        "f6a321279104fa2ed75e93c41630ba8f76b87fe1689edcbea2b764f175d9453c"
    ),
}


HOME_SCRIPT = "home_script"
PASSPORT_SCRIPT = "passport_script"
PAGE_SCRIPTS = frozenset({HOME_SCRIPT, PASSPORT_SCRIPT})
PASSPORT_HOST = "lf-ucenter-web.yhgfb-cn-static.com"


def passport_script_path(path: str) -> bool:
    # 允许静态分包文件名中的 @、~ 等字符。禁止编码分隔符和路径归一化。
    if len(path) > 2048 or ".." in path or "/./" in path:
        return False
    if not re.fullmatch(r"(?:/[a-zA-Z0-9_@~!$+,()=.-]+)+\.js", path):
        return False
    return {"web", "passport"}.issubset(re.split(r"[^a-z0-9]+", path.lower()))


def home_script_candidate(url: str) -> bool:
    if len(url) > 2048 or not re.fullmatch(
        r"https://[a-z0-9-]+(?:\.[a-z0-9-]+)*\.zijieapi\.com/"
        r"(?:[a-zA-Z0-9_.-]+/)*index(?:[.-][a-zA-Z0-9_-]+)*\.js",
        url,
    ):
        return False
    path = urlsplit(url).path
    return ".." not in path and "/./" not in path and "web" in re.split(r"[/_.-]", path.lower())


def followup(platform: Platform, url: str) -> str | None:
    if platform != "douyin" or not url.startswith("https://") or not url.isascii():
        return None
    if re.search(r"[\\#\x00-\x20\x7f]", url):
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    host = parsed.netloc
    if not re.fullmatch(r"[a-z0-9.-]+", host):
        return None
    if host.endswith(".zijieapi.com") and home_script_candidate(url):
        return HOME_SCRIPT
    if host == PASSPORT_HOST and "?" not in url and passport_script_path(parsed.path):
        return PASSPORT_SCRIPT
    key = hashlib.sha256((host + parsed.path).encode()).hexdigest()
    if key == FORM and host == "verify.zijieapi.com":
        return key
    if (
        "?" not in url
        and parsed.path.endswith(".js")
        and SCRIPTS.get(key) == hashlib.sha256(host.encode()).hexdigest()
    ):
        return key
    return None


def verification_result(body: bytes) -> str:
    if len(body) > 65536:
        return "unknown"
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return "unknown"
    if not isinstance(data, dict) or type(data.get("code")) is not int:
        return "unknown"
    code = data["code"]
    if not 0 <= code <= 9999:
        return "unknown"
    label = f"code_{code}"
    for key in ("message", "msg"):
        value = data.get(key)
        if not isinstance(value, str):
            continue
        value = value.strip().lower()
        if value in ("success", "ok", "成功", "验证成功", "验证通过", "verify success"):
            return label + "_success"
        if any(word in value for word in ("网络", "network", "timeout")):
            return label + "_network"
        if any(word in value for word in ("重试", "失败", "错误", "fail", "error", "invalid")):
            return label + "_error"
    return label + "_unspecified"
