from finintel.timeline.summary_plan import CHAPTER_REQUIREMENTS, chapter_payload


def test_leaf_chapters_keep_concise_budget_without_mutating_input() -> None:
    original = {"timeline": [], "requirements": "完整综述和详述"}
    result = chapter_payload(original)

    assert original["requirements"] == "完整综述和详述"
    assert result["timeline"] is original["timeline"]
    assert result["requirements"] == CHAPTER_REQUIREMENTS
    assert "不超过80字" in result["requirements"]
    assert "不生成综述、补充或详述" in result["requirements"]
    assert "不为凑字数扩写" in result["requirements"]
