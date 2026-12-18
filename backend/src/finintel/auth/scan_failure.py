"""只允许已知的页面停止原因跨越授权边界。"""

from enum import StrEnum


class ScanFailure(StrEnum):
    CHALLENGE = "SCAN_CHALLENGE"
    FRAME = "SCAN_FRAME"
    QR_REJECTED = "SCAN_QR_REJECTED"


class ScanBlocked(OSError):
    def __init__(self, code: ScanFailure):
        super().__init__(code.value)
        self.code = code


def public_failure(platform: str, state: str, error: str | None) -> ScanFailure | None:
    if platform == "douyin" and state == "failed" and error is not None:
        try:
            return ScanFailure(error)
        except ValueError:
            return None
    return None
