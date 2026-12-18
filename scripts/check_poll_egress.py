"""离线检查轮询对比路径在通用 gateway.permitted 路径策略的准入情况，不发送请求。"""

from typing import Literal

from finintel.auth.gateway import permitted
from finintel_poc03.poll_replay import HOSTS


def main() -> int:
    print("仅检查通用网关，不覆盖专用代理、授权或真实可达性。")
    blocked = False
    for path, host in HOSTS.items():
        platform: Literal["bilibili", "douyin"] = (
            "bilibili" if host == "api.live.bilibili.com" else "douyin"
        )
        allowed = permitted(platform, f"https://{host}{path}")
        blocked |= not allowed
        print(platform, path, "路径允许" if allowed else "通用网关未放行")
    return 1 if blocked else 0


if __name__ == "__main__":
    raise SystemExit(main())
