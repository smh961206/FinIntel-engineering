"""业务读取的受限信号，禁止传播平台响应内容。"""

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime


class VerificationStopped(OSError):
    pass


class Limited(OSError):
    def __init__(self, value: str | None = None):
        super().__init__("平台限频")
        self.delay: float | None = None
        if value:
            try:
                if value.isascii() and value.isdigit():
                    self.delay = float(int(value))
                else:
                    self.delay = (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                pass


class EnterUnavailable(OSError):
    """仅用于已绑定的抖音直播页，异常消息不包含平台数据。"""

    def __init__(self, reason: str):
        if reason not in ENTER_RETRY and reason not in (
            "ENTER_REJECTED",
            "ENTER_INVALID",
            "ENTER_MISMATCH",
        ):
            raise ValueError("未定义的直播页诊断分类")
        self.reason = reason
        super().__init__(reason)


ENTER_RETRY = frozenset(
    {"ENTER_NAV_TIMEOUT", "ENTER_NOT_SENT", "ENTER_NO_RESPONSE", "ENTER_SERVER_ERROR"}
)
