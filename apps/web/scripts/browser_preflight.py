"""本机浏览器验收前检查 Codex 执行环境，保留 Chromium 自身的沙箱。"""

import os
import sys


def require_local_browser() -> None:
    if sys.platform == "darwin" and os.environ.get("CODEX_SANDBOX") == "seatbelt":
        raise SystemExit(
            "浏览器测试未执行。macOS 的 Codex 沙箱会阻止 Chrome 启动。"
            "请仅为浏览器测试申请 require_escalated，勿在当前沙箱内重试。"
        )


if __name__ == "__main__":
    require_local_browser()
