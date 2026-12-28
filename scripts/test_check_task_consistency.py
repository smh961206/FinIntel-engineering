"""日期审计沿用原始台账，显式核对现行台账时才要求跟上后续任务和状态。"""

from pathlib import Path

import check_task_consistency as check
import pytest
import yaml

HEADER = "| 任务 | 状态 | 实现与证据 | 差异与处置 | 仍需验收 |\n|---|---|---|---|---|\n"
ROW = "| M0-01 | passed | [核验](../proof.md#范围) | 无差异 | 已验收 |\n"


def _write_plans(root: Path, statuses: dict[str, str]) -> None:
    for name, tasks in (
        ("backlog", [{"id": k, "status": v} for k, v in statuses.items()]),
        ("progress", {k: {"status": v} for k, v in statuses.items()}),
    ):
        (root / check.DEV / f"{name}.yaml").write_text(yaml.safe_dump({"tasks": tasks}))


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(check, "ROOT", tmp_path)
    directory = tmp_path / check.AUDIT
    directory.mkdir(parents=True)
    (tmp_path / check.DEV / "proof.md").write_text("# 范围\n")
    tasks = {}
    for index, name in enumerate(check.GROUPS):
        key = f"M0-{index:02d}"
        tasks[key] = "passed"
        (directory / f"{name}.md").write_text(HEADER + ROW.replace("M0-01", key))
    _write_plans(tmp_path, tasks)
    baseline = tmp_path / check.BASELINE
    baseline.parent.mkdir(parents=True)
    baseline.write_text(yaml.safe_dump({"revision": "original", "tasks": tasks}))
    return tmp_path


def test_snapshot_and_explicit_current(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert check.main([]) == 0
    assert check.main(["--current"]) == 0
    tasks = check.current_tasks(repo)
    tasks.update({"M0-01": "in_progress", "M6-01": "not_started"})
    _write_plans(repo, tasks)
    assert check.main([]) == 0
    assert check.main(["--current"]) == 1
    errors = capsys.readouterr().err
    assert "M0-01" in errors
    assert "in_progress" in errors
    assert "M6-01" in errors
    (repo / check.AUDIT / "m0.md").write_text(
        HEADER
        + ROW.replace("passed", "in_progress")
        + ROW.replace("M0-01", "M6-01").replace("passed", "not_started")
    )
    assert check.main(["--current"]) == 0
    assert check.main([]) == 1


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (HEADER, "漏项"),
        (HEADER + ROW + ROW, "重复任务"),
        (HEADER + ROW.replace("M0-01", "M0-00"), "首次见 poc.md"),
        (HEADER + ROW.replace("M0-01", "`M0-01`"), "纯 ID"),
        (HEADER + ROW.replace("passed", "`passed`"), "状态"),
        (HEADER.replace("仍需验收", "验收") + ROW, "表头"),
        ("```md\n" + HEADER + ROW + "```\n", "表头"),
        (HEADER + ROW.replace("[核验](../proof.md#范围)", " "), "「实现与证据」为空"),
        (HEADER + ROW.replace("无差异", "—"), "「差异与处置」为空"),
        (HEADER + ROW.replace("已验收", "待补"), "「仍需验收」为空"),
        (HEADER + ROW.replace("../proof.md", "https://example.org"), "缺少有效"),
        (HEADER + ROW.replace("../proof.md", "/tmp/outside"), "越出仓库"),
        (HEADER + ROW.replace("../proof.md", "../../../../outside.md"), "越出仓库"),
        (HEADER + ROW.replace("已验收", "[失效](no.md)"), "断链"),
        (HEADER + ROW.replace("范围", "未知标题"), "锚点"),
        (HEADER + ROW.replace("范围", "L1-L2"), "行号越界"),
        (HEADER + ROW.replace("已验收", "列 | 溢出"), "列数"),
        (
            HEADER + ROW.replace("[核验](../proof.md#范围)", "`[示例](../proof.md)`"),
            "缺少有效",
        ),
    ],
)
def test_broken_table(repo: Path, body: str, reason: str) -> None:
    (repo / check.AUDIT / "m0.md").write_text(body)
    errors = check.audit(repo, check.current_tasks(repo))
    assert any(reason in msg for msg in errors), errors


def test_missing_file_and_outside_symlink(repo: Path) -> None:
    directory = repo / check.AUDIT
    (directory / "m0.md").unlink()
    (directory / "out").symlink_to(repo.parent)
    (directory / "mob.md").write_text(HEADER + ROW.replace("../proof.md", "out"))
    errors = check.audit(repo, check.current_tasks(repo))
    assert any("缺少仓库内审计文件 m0.md" in msg for msg in errors)
    assert any("越出仓库" in msg for msg in errors)


def test_real_markdown_parsing(repo: Path) -> None:
    (repo / check.DEV / "a (b).py").write_text("# 一\n# 二\n")
    (repo / check.AUDIT / "m0.md").write_text(
        HEADER + ROW.replace("[核验](../proof.md#范围)", r"[查\|看](../a%20(b).py#L2)")
    )
    assert check.main([]) == 0


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        (ROW, "审计表外"),
        (HEADER.replace("差异与处置", "差异") + ROW, "表头不符"),
        ("\n".join("> " + line for line in (HEADER + ROW).splitlines()), "重复任务"),
    ],
)
def test_valid_table_cannot_hide_extra_rows(
    repo: Path, extra: str, reason: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = repo / check.AUDIT / "m0.md"
    path.write_text(HEADER + ROW + "\n" + extra)
    for args in ([], ["--current"]):
        assert check.main(args) == 1
        assert reason in capsys.readouterr().err
    path.write_text(HEADER + ROW + "\n~~~md\n" + extra + "\n~~~\n")
    assert check.main([]) == 0


@pytest.mark.parametrize("blank", ["&nbsp;", "\u3000", "\u200b", "&#xfeff;"])
def test_invisible_evidence_and_link_labels(repo: Path, blank: str) -> None:
    path = repo / check.AUDIT / "m0.md"
    proof = "[核验](../proof.md#范围)"
    path.write_text(HEADER + ROW.replace(proof, blank).replace("已验收", proof))
    errors = check.audit(repo, check.current_tasks(repo))
    assert any("「实现与证据」为空" in msg for msg in errors)
    path.write_text(HEADER + ROW.replace("[核验]", f"已查阅[{blank}]"))
    assert check.main(["--current"]) == 1


@pytest.mark.parametrize("fragment", ["示例标题", "fake", "inline"])
def test_fenced_or_inline_code_is_not_an_anchor(repo: Path, fragment: str) -> None:
    proof = repo / check.DEV / "proof.md"
    proof.write_text(
        '# 范围\n\n~~~\n# 示例标题\n<a id="fake"></a>\n~~~\n\n`<a id="inline"></a>`\n'
    )
    (repo / check.AUDIT / "m0.md").write_text(HEADER + ROW.replace("范围", fragment))
    assert check.main([]) == 1
    proof.write_text(f"# 范围\n\n# **{fragment}**\n")
    assert check.main(["--current"]) == 0


def test_local_jump_checked_but_cannot_replace_repository_evidence(repo: Path) -> None:
    path = repo / check.AUDIT / "m0.md"
    body = "# 范围\n\n" + HEADER + ROW.replace("已验收", "[复核](#范围)")
    path.write_text(body)
    assert check.main([]) == 0
    path.write_text(body.replace("复核](#范围)", "复核](#失效)"))
    assert check.main([]) == 1
    path.write_text(body.replace("../proof.md", ""))
    assert check.main([]) == 1


@pytest.mark.parametrize("ledger", ["progress", "backlog"])
@pytest.mark.parametrize("intro", [False, True])
def test_task_line_drift_is_checked_only_against_current_ledger(
    repo: Path, ledger: str, intro: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    path = repo / check.AUDIT / "m0.md"
    target = repo / check.DEV / f"{ledger}.yaml"
    text = target.read_text()
    start = next(i for i, row in enumerate(text.splitlines(), 1) if "M0-01" in row)
    link = f"[任务 M0-01](../{ledger}.yaml#L{start})"
    body = (
        link + "\n\n" + HEADER + ROW if intro else HEADER + ROW.replace("已验收", link)
    )
    path.write_text(body)
    assert check.main(["--current"]) == 0
    # 前一任务增加字段，原链接依然在文件范围内，恰好落在含目标 ID 的前一任务正文。
    indent = "    " if ledger == "progress" else "  "
    target.write_text(
        text.replace("status: passed", f"status: passed\n{indent}note: M0-01", 1)
    )
    assert check.main([]) == 0
    assert check.main(["--current"]) == 1
    assert "M0-01 行号已偏离" in capsys.readouterr().err
    path.write_text(body.replace(f"#L{start}", ""))
    assert check.main(["--current"]) == 0
    # 可引用其他任务。不能把本行 ID 当成依赖链接的真实归属。
    path.write_text(body.replace("任务 M0-01", "前置 M0-00"))
    assert check.main(["--current"]) == 0


@pytest.mark.parametrize(
    ("name", "content", "error"),
    [
        ("progress", "tasks: {}", "任务不一致"),
        ("progress", "tasks:\n  X: {}\n  X: {}", "重复字段"),
        (
            "backlog",
            "tasks: [{id: X, status: passed}, {id: X, status: passed}]",
            "重复任务",
        ),
    ],
)
def test_reject_bad_ledger(repo: Path, name: str, content: str, error: str) -> None:
    (repo / check.DEV / f"{name}.yaml").write_text(content)
    with pytest.raises(ValueError, match=error):
        check.current_tasks(repo)


def test_plan_and_progress_disagree(repo: Path) -> None:
    path = repo / check.DEV / "progress.yaml"
    path.write_text(path.read_text().replace("passed", "blocked", 1))
    with pytest.raises(ValueError, match="状态不一致"):
        check.current_tasks(repo)


def test_audit_transition_checks_both_ledgers(repo: Path) -> None:
    tasks = check.current_tasks(repo)
    tasks["M0-01"] = "in_progress"
    _write_plans(repo, tasks)
    page = repo / check.AUDIT / "m0.md"
    page.write_text(HEADER + ROW.replace("passed", "passed → in_progress"))
    assert check.main([]) == check.main(["--current"]) == 0
    page.write_text(HEADER + ROW.replace("passed", "not_started → in_progress"))
    assert check.main([]) == 1
    page.write_text(HEADER + ROW.replace("passed", "passed → not_started"))
    assert check.main(["--current"]) == 1
    page.write_text(HEADER + ROW.replace("passed", "passed → → in_progress"))
    assert check.main([]) == check.main(["--current"]) == 1
