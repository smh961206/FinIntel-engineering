"""ADR-201 直播处理修复的离线回归。"""

from finintel.runtime.worker import _publication_reason


def test_publication_reason_keeps_short_internal_category() -> None:
    assert _publication_reason(ValueError("主题跨越缺口，须拆分")) == (
        "ValueError: 主题跨越缺口，须拆分"
    )
    assert _publication_reason(ValueError("SELECT * FROM tasks")) == "ValueError"
    assert _publication_reason(ValueError("/data/media/secret")) == "ValueError"
