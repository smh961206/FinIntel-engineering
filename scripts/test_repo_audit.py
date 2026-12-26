"""仅使用临时本地 Git 仓库和内存样本，验证体积统计及引用分类。"""

from pathlib import Path

import pytest
from repo_audit import audit, duplicates, git, modules


def test_entrypoints_imports_cycles_and_test_boundaries() -> None:
    sources = {
        "compose.yaml": "command: python -m finintel.main",
        "backend/src/finintel/main.py": "from . import first",
        "backend/src/finintel/first.py": "import finintel.deep",
        "backend/src/finintel/deep.py": "pass",
        "backend/src/finintel/cli.py": "if __name__ == '__main__': pass",
        "backend/src/finintel/ddl.py": "pass",
        "backend/alembic/versions/one.py": "from finintel.ddl import init",
        "backend/src/finintel/fixture.py": "pass",
        "backend/tests/test_demo.py": "from finintel import fixture",
        "backend/src/finintel/loop_a.py": "from .loop_b import b",
        "backend/src/finintel/loop_b.py": "from .loop_a import a",
        "apps/web/index.html": '<script src="/src/main.tsx"></script>',
        "apps/web/src/main.tsx": 'import "./menu"; import("./lazy"); import "./missing";',
        "apps/web/src/menu/index.ts": 'export { a } from "../a";',
        "apps/web/src/lazy.tsx": "export {}",
        "apps/web/src/a.ts": "export const a = 1;",
        "apps/web/src/menu.test.ts": 'import "./fixture";',
        "apps/web/src/fixture.ts": "export {}",
        "apps/web/scripts/probe.py": """script = 'import "./src/relative.ts"'""",
        "apps/web/src/old.tsx": "export {}",
    }
    result = modules({path: ("oid", 1) for path in sources}, sources)
    assert result["unreachable"] == [
        "apps/web/src/old.tsx",
        "backend/src/finintel/loop_a.py",
        "backend/src/finintel/loop_b.py",
    ]
    assert result["test_only"] == ["apps/web/src/fixture.ts", "backend/src/finintel/fixture.py"]
    assert result["missing_web_imports"] == ["apps/web/src/main.tsx → ./missing"]


def test_duplicates_skip_placeholders_and_evidence() -> None:
    assert duplicates(
        {
            "a.py": ("same", 10),
            "b.py": ("same", 10),
            "docs/history/a.py": ("same", 10),
            "docs/x/evidence/b.py": ("same", 10),
            "docs/development/supply-chain/reports/y": ("same", 10),
            "a/.gitkeep": ("same", 10),
            "empty": ("zero", 0),
            "other": ("zero", 0),
        }
    ) == [["a.py", "b.py"]]


def test_only_committed_files_count_and_shallow_history_is_explicit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_COMMON_DIR",
    ):
        monkeypatch.delenv(key, raising=False)
    source = tmp_path / "local"
    source.mkdir()
    git(source, "init", "-q")
    path = source / "docs/说明.md"
    path.parent.mkdir()
    web = source / "apps/web/src"
    web.mkdir(parents=True)
    for body in ("One", "两条"):
        path.write_text(body, encoding="utf-8")
        (web / f"{body}.ts").write_text("export {}", encoding="utf-8")
        git(source, "add", "docs", "apps")
        git(
            source,
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "--no-gpg-sign",
            "-qm",
            "fixture",
        )
    path.write_text("uncommitted", encoding="utf-8")
    report = audit(source, "HEAD", 5)
    assert not report["shallow"]
    assert [row["docs_bytes"] for row in report["history"]] == [3, 6]
    assert audit(source, "HEAD~1", 1)["history"] == report["history"][:1]
    new = audit(source, "HEAD", 1, "HEAD~1")
    assert new["unreachable"] == ["apps/web/src/两条.ts"]
    assert new["duplicates"] == [["apps/web/src/One.ts", "apps/web/src/两条.ts"]]
    git(tmp_path, "clone", "-q", "--depth=1", source.as_uri(), "shallow")
    shallow = audit(tmp_path / "shallow", "HEAD", 5)
    assert shallow["shallow"]
    assert shallow["history"] == report["history"][-1:]
