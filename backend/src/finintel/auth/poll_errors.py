"""业务读取的受限信号，禁止传播平台响应内容。"""

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime


class VerificationStopped(OSError):
    pass


VERIFY_DETAILS = {
    "本人验证未完成": "incomplete",
    "抖音再次要求本人验证": "repeated",
    "未出现可操作的抖音验证控件": "controls_missing",
    "抖音未提供可操作的验证页面": "page_missing",
    "抖音未返回业务结果": "no_result",
}


def verification_detail(error: BaseException) -> str:
    return VERIFY_DETAILS.get(str(error), "stopped")


POLL_TEMPORARY_REASONS = frozenset(
    {"NAV_TIMEOUT", "SERVER_ERROR", "NETWORK_INTERRUPTED", "NO_RESPONSE"}
)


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


class PollTemporary(OSError):
    """已识别的临时网络/服务故障，禁止携带响应正文或地址。"""

    def __init__(self, reason: str):
        if reason not in POLL_TEMPORARY_REASONS:
            raise ValueError("临时故障分类无效")
        self.reason = reason
        super().__init__(reason)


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


def temporary_http_error(status: int) -> PollTemporary | None:
    """把两端共有的只读 HTTP 瞬时状态映射为固定分类，不传播响应内容。"""
    if status == 408:
        return PollTemporary("NETWORK_INTERRUPTED")
    if status in (500, 502, 503, 504):
        return PollTemporary("SERVER_ERROR")
    return None


ENTER_RETRY = frozenset(
    {"ENTER_NAV_TIMEOUT", "ENTER_NOT_SENT", "ENTER_NO_RESPONSE", "ENTER_SERVER_ERROR"}
)

# 在播检测可能先于官方取流页状态完成传播。只允许“同一场新鲜 LIVE 再次确认”后
# 由常态录制器在预检阶段有界复核，不把该分类当成新请求可任意重试的临时错误。
ENTER_RECOVERABLE = ENTER_RETRY | frozenset({"ENTER_NOT_LIVE", "ENTER_STREAM_MISSING"})
