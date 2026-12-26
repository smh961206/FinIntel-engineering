"""核对 UI/UX 分册、跨文档锚点和验收编号。"""

import re
from pathlib import Path
from urllib.parse import unquote

DOCS = Path(__file__).resolve().parents[1] / "docs"
ENTRY = DOCS / "design/ui-ux.md"
CHAPTERS = ENTRY.with_suffix("")


def anchors(path: Path) -> set[str]:
    text = path.read_text()
    headings = re.findall(r"^#{1,6} (.+)$", text, re.MULTILINE)
    legacy = re.findall(r'^<a id="([\w-]+)"></a>$', text, re.MULTILINE)
    return {
        re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-") for title in headings
    } | set(legacy)


def test_chapter_navigation_and_anchors() -> None:
    chapters = set(CHAPTERS.glob("*.md"))
    linked = {
        ENTRY.parent / p
        for p in re.findall(r"\]\((ui-ux/[^#)]+\.md)", ENTRY.read_text())
    }
    assert chapters and linked == chapters
    for source in chapters | {ENTRY}:
        text = source.read_text()
        if source != ENTRY:
            assert "](../ui-ux.md)" in text
        for target in re.findall(r"\]\(([^)]+)\)", text):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            relative, _, fragment = unquote(target).partition("#")
            path = (source.parent / relative).resolve() if relative else source
            assert path.exists(), (source, target)
            if fragment:
                assert fragment in anchors(path), (source, target)


def test_legacy_ui_links_continue_to_resolve() -> None:
    available = anchors(ENTRY)
    for source in DOCS.rglob("*.md"):
        if {"history", "evidence", "reports"}.intersection(source.parts):
            continue
        for link in re.findall(r"\]\([^)]*?ui-ux\.md#([^)]+)\)", source.read_text()):
            assert unquote(link) in available, (source, link)


def test_ui_acceptance_ids_match_traceability() -> None:
    def identifiers(path: Path) -> list[str]:
        return sorted(re.findall(r"^\| \[?(UI-\d+)\b", path.read_text(), re.MULTILINE))

    actual = identifiers(ENTRY)
    assert actual and len(actual) == len(set(actual))
    assert actual == identifiers(DOCS / "development/traceability.md")


def test_experience_covers_every_ui_scenario() -> None:
    scenarios = set(re.findall(r"^\| (UI-\d+)\b", ENTRY.read_text(), re.MULTILINE))
    linked = set(re.findall(r"\bUI-\d+\b", (DOCS / "design/experience.md").read_text()))
    assert linked == scenarios
