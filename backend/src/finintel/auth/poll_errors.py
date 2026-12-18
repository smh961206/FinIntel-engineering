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
