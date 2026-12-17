"""仅允许已验证身份的脱敏昵称进入私有通道。"""

import re
import unicodedata
from dataclasses import dataclass

MASK = r"^[^\s*]?\*{3}[^\s*]?$"


def mask_nickname(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    name = unicodedata.normalize("NFC", value.strip())
    if not name or any(unicodedata.category(c).startswith("C") for c in name):
        return None
    first = name[0] if len(name) >= 2 else ""
    last = name[-1] if len(name) >= 3 else ""
    return first + "***" + last if "*" not in (first, last) else None


@dataclass(frozen=True, slots=True)
class VerifiedNickname:
    masked: str

    def __post_init__(self) -> None:
        if not re.fullmatch(MASK, self.masked):
            raise ValueError("昵称未脱敏")
