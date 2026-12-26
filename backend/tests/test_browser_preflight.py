"""只验证本机测试的启动条件，不创建浏览器进程。"""

import runpy
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "apps/web/scripts"


@pytest.mark.parametrize("name", ["test_notifications_browser.py", "test_live_lookup.py"])
def test_rejects_before_playwright(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    playwright = pytest.importorskip("playwright.sync_api")
    start = Mock(side_effect=AssertionError("不应启动 Playwright"))
    monkeypatch.setattr(playwright, "sync_playwright", start)
    monkeypatch.syspath_prepend(str(SCRIPTS))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("CODEX_SANDBOX", "seatbelt")
    with pytest.raises(SystemExit, match="require_escalated"):
        runpy.run_path(str(SCRIPTS / name), run_name="__main__")
    start.assert_not_called()


@pytest.mark.parametrize(("platform", "sandbox"), [("darwin", ""), ("linux", "landlock")])
def test_permits_other_environments(
    platform: str, sandbox: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setenv("CODEX_SANDBOX", sandbox)
    runpy.run_path(str(SCRIPTS / "browser_preflight.py"), run_name="__main__")


def test_web_browser_scripts_use_preflight() -> None:
    for script in SCRIPTS.glob("*.py"):
        source = script.read_text()
        if ".chromium.launch(" in source:
            assert "require_local_browser()" in source.partition(".chromium.launch(")[0], script
    batch = (SCRIPTS / "check_ui.sh").read_text()
    assert "scripts/browser_preflight.py" in batch.partition("mktemp")[0]
