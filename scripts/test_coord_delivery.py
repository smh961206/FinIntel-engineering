"""在临时 Git 仓库验证 P2。所有外部验收、发布与报告均为夹具。"""

import json
import sys
from pathlib import Path

from test_coord import claim, cli, git
from test_coord import repo as repo_fixture

repo = repo_fixture


def edit(tree: Path, name: str, content: str = "edit") -> None:
    (tree / name).write_text(content)
    git(tree, "add", name)
    git(tree, "commit", "-m", name)


def validate(
    tree: Path,
    who: str,
    action: str = "validate",
    result: str = "<testcase/>",
    program: str = "",
    config: str = "cfg",
    code: int = 0,
    fresh: bool = False,
) -> str:
    xml = f"<testsuite>{result}</testsuite>"
    return cli(
        tree,
        who,
        action,
        "--suite",
        "offline",
        "--environment",
        "py312",
        "--config",
        config,
        "--sample",
        "fixture",
        *(["--fresh"] if fresh else []),
        "--",
        sys.executable,
        "-c",
        f"from pathlib import Path; import sys; {program}Path(sys.argv[1]).write_text({xml!r})",
        "{junit}",
        code=code,
    )


def submit(root: Path, name: str = "A") -> Path:
    tree = claim(root, name, name)
    edit(tree, name)
    cli(tree, name, "submit")
    return tree


def view(root: Path, action: str) -> list[dict[str, str]]:
    return [json.loads(s) for s in cli(root, "reader", action).splitlines()]


def test_sharing_and_failure(repo: Path) -> None:
    a, b = claim(repo, "A", "a"), claim(repo, "B", "b")
    marker = repo / "count"
    program = f"Path({str(marker)!r}).open('a').write('X'); "
    validate(a, "A", program=program)
    assert "精确复用" in validate(b, "B", program=program)
    validate(b, "B", program=program, config="changed")
    validate(b, "B", program=program, fresh=True)
    assert marker.read_text() == "XXX"
    edit(b, "b")
    validate(b, "B", program=program)
    assert marker.read_text() == "XXXX"
    for bad in ("", "<testcase><skipped/></testcase>", "<testcase><error/></testcase>", "<bad>"):
        validate(a, "A", result=bad, code=2)
    validate(a, "A", program="raise SystemExit(7); ", code=7)
    validate(a, "A", program="Path('feature').write_text('mutated'); ", code=2)
    assert (repo / "feature").read_text() == "baseline"
    assert view(repo, "evidence")[-1]["result"] == "failed"
    assert str(marker) not in cli(a, "A", "evidence")


def test_queue_and_final_version(repo: Path) -> None:
    a, b = submit(repo), submit(repo, "B")
    cli(a, "A", "submit", code=2)
    cli(a, "A", "release", code=2)
    cli(a, "A", "integrate", "--confirm", "1", code=2)
    validate(b, "B", "regress", code=2)
    validate(a, "A", "regress")
    cli(a, "A", "integrate", "--confirm", "2", code=2)
    validate(a, "A", "regress", result="", code=2)
    cli(a, "A", "integrate", "--confirm", "1", code=2)
    validate(a, "A", "regress")
    edit(repo, "parallel")
    cli(a, "A", "integrate", "--confirm", "1", code=2)
    assert not (repo / "A").exists()
    validate(a, "A", "regress", program="assert Path('parallel').exists(); ")
    cli(a, "A", "integrate", "--confirm", "1")
    assert (repo / "parallel").read_text() == "edit"
    assert (repo / "A").read_text() == "edit"
    validate(b, "B", "regress", program="assert Path('A').exists(); ")
    cli(b, "B", "integrate", "--confirm", "2")
    assert [r["state"] for r in view(repo, "queue")] == ["merged", "merged"]


def test_conflicts_and_withdraw(repo: Path) -> None:
    a = submit(repo)
    edit(repo, "A", "other")
    validate(a, "A", "regress", code=2)
    assert (repo / "A").read_text() == "other"
    cli(a, "A", "withdraw")
    edit(a, "A", "new")
    cli(a, "A", "submit")
    edit(a, "A", "later")
    validate(a, "A", "regress", code=2)
    assert [r["state"] for r in view(repo, "queue")] == ["withdrawn", "queued"]


def test_handoff(repo: Path) -> None:
    a = claim(repo, "A", "a")
    (a / "a").write_text("draft")
    cli(a, "A", "handoff", "--done", "部分", "--next", "补测", "--blocker", "待验")
    cli(a, "A", "verify", code=2)
    assert "补测" in cli(repo, "B", "history", "A")
    gen = json.loads(cli(repo, "B", "status").splitlines()[0])["generation"]
    cli(repo, "B", "recover", "A", "--confirm-stopped", gen)
    cli(a, "B", "verify")
    cli(a, "A", "verify", code=2)
    assert (a / "a").read_text() == "draft"
    assert view(repo, "history")[-1]["action"] == "recover"


def test_deploy_requires_confirmation(repo: Path) -> None:
    a = submit(repo)
    validate(a, "A", "regress")
    cli(a, "A", "integrate", "--confirm", "1")
    revision = view(repo, "queue")[0]["merged"]
    deploy = (
        "run",
        "--resource",
        "deploy",
        "--delivery",
        "1",
        "--target",
        "fake-web",
        "--baseline",
        "prev",
        "--",
        sys.executable,
        "-c",
        f"import os; assert os.environ['COORD_REVISION']=={revision!r}",
    )
    cli(a, "A", *deploy)
    cli(a, "A", "release", code=2)
    cli(a, "A", *deploy, code=2)
    record = ("record", "1", "--proof", "fixture", "--revision", revision, "--stage")
    cli(repo, "B", *record, "deployed", "--attempt", "1", code=2)
    cli(repo, "A", *record, "accepted", code=2)
    cli(repo, "A", *record, "deployed", "--attempt", "2", code=2)
    cli(repo, "A", *record, "deployed", "--attempt", "1")
    cli(a, "A", *deploy, code=2)
    for stage in ("ci", "test", "accepted"):
        cli(repo, "A", *record, stage)
    cli(a, "A", "release")
    assert "accepted" in cli(repo, "A", "history")


def test_recycle_guards(repo: Path) -> None:
    a = submit(repo)
    validate(a, "A", "regress")
    cli(a, "A", "integrate", "--confirm", "1")
    head = view(repo, "queue")[0]["head"]
    cmd = ("recycle", "1", "--confirm", head)
    cli(repo, "A", *cmd, code=2)
    cli(a, "A", "release")
    cli(repo, "B", *cmd, code=2)
    cli(repo, "A", "recycle", "1", "--confirm", "bad", code=2)
    git(repo, "worktree", "lock", str(a))
    cli(repo, "A", *cmd, code=2)
    git(repo, "worktree", "unlock", str(a))
    (repo / ".git/info/exclude").write_text("private.tmp\n")
    (a / "private.tmp").write_text("fixture")
    cli(repo, "A", *cmd, code=2)
    (a / "private.tmp").rename(repo / "saved")
    assert "仅预览" in cli(repo, "A", "recycle", "1")
    assert a.exists()
    cli(repo, "A", *cmd)
    assert not a.exists()
    assert (repo / "saved").read_text() == "fixture"
    assert (repo / "A").read_text() == "edit"


def test_latest_failure_blocks_merge(repo: Path) -> None:
    a = submit(repo)
    trigger = repo / "should-fail"
    probe = f"assert not Path({str(trigger)!r}).exists(); "
    validate(a, "A", "regress", program=probe)
    trigger.touch()
    validate(a, "A", program=probe, fresh=True, code=1)
    validate(a, "A", program=probe, code=1)
    cli(a, "A", "integrate", "--confirm", "1", code=2)
    assert not (repo / "A").exists()
    trigger.unlink()
    validate(a, "A", "regress", program=probe)
    cli(a, "A", "integrate", "--confirm", "1")
    cli(a, "A", "handoff", "--done", "已合入", "--next", "核对交付")
    revision = view(repo, "queue")[0]["merged"]
    cli(
        repo,
        "A",
        "record",
        "1",
        "--proof",
        "fixture",
        "--revision",
        revision,
        "--stage",
        "ci",
        code=2,
    )
    cli(a, "A", "release", code=2)
