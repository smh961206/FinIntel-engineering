"""关场 FLV 检查入口。仅用临时文件、假挂载和合成的只读结果。"""

import json
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import check_closed_flv as check
import check_live_recovery as gate
import pytest

ARGS = ["--detected-at", "2026-12-27T11:08:00.127950+08:00", "--run-no", "1"]


@pytest.fixture
def deployed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Mock:
    service = Mock()
    service.gate.return_value = True
    service.target.return_value = "database"
    service.inventory.return_value = {"api": "api", "collector": "collector"}
    service.mismatches.return_value = []
    service.scan.return_value = {"status": "OK"}
    service.row = {
        "run": str(uuid4()),
        "session": str(uuid4()),
        "fence": 1,
        "input": {
            "size": 42,
            "sha256": "b" * 64,
            "manifest_sha256": "a" * 64,
            "name": "capture-input.flv",
        },
    }

    def docker(*args: str, query: str | None = None) -> str:
        if args[0] == "inspect":
            access = "false" if args[-1] == "api" else "true"
            return f"bind {access} {tmp_path}"
        assert args[:5] == ("exec", "-i", "database", "psql", "-XwAtq")
        assert "detected=2026-12-27T03:08:00.127950+00:00" in args
        assert "run_no=1" in args
        assert query
        assert query.strip().startswith("BEGIN READ ONLY;")
        assert "SET LOCAL ROLE finintel_app;" in query
        assert "s.state='CLOSED'" in query
        assert "expires_at>clock_timestamp()" in query
        assert "history.deleted.live." in query
        assert "LIMIT 2" in query
        assert ":'detected'::timestamptz" in query
        return json.dumps(service.row) if service.row else ""

    service.docker.side_effect = docker
    monkeypatch.setattr(check, "MEDIA", tmp_path)
    monkeypatch.setattr(gate, "docker", service.docker)
    monkeypatch.setattr(gate, "inspect_recording", service.gate)
    monkeypatch.setattr(gate, "target", service.target)
    monkeypatch.setattr(check, "inventory", service.inventory)
    monkeypatch.setattr(check, "mismatches", service.mismatches)
    monkeypatch.setattr(check, "inspect_timeline", service.scan)
    return service


@pytest.mark.parametrize("checks", [[False], [True, False]])
def test_recheck_protection_before_any_media(deployed: Mock, checks: list[bool]) -> None:
    deployed.gate.side_effect = checks
    assert check.main(ARGS) == 2
    deployed.scan.assert_not_called()
    if len(checks) == 1:
        deployed.docker.assert_not_called()


@pytest.mark.parametrize(("status", "code"), [("OK", 0), ("REJECTED", 1), ("INVALID_EVIDENCE", 1)])
def test_only_fixed_target_and_result(
    deployed: Mock, tmp_path: Path, capsys: pytest.CaptureFixture[str], status: str, code: int
) -> None:
    deployed.scan.return_value = {"status": status}
    assert check.main(ARGS) == code
    assert json.loads(capsys.readouterr().out) == {"status": status}
    assert deployed.scan.call_args.args == (tmp_path / deployed.row["run"].replace("-", ""),)
    assert deployed.scan.call_args.kwargs["session"] == deployed.row["session"]
    assert deployed.scan.call_args.kwargs["evidence"].size == 42
    assert deployed.mismatches.call_count == 4
    assert deployed.gate.call_count == 2


@pytest.mark.parametrize("bad", ["missing", "code", "mount", "path", "fence", "run", "format"])
def test_refuse_unverified_source(
    deployed: Mock, bad: str, capsys: pytest.CaptureFixture[str]
) -> None:
    if bad == "missing":
        deployed.row = None
    elif bad == "code":
        deployed.mismatches.return_value = ["recording/flv_timeline"]
    elif bad == "mount":
        deployed.docker.side_effect = None
        deployed.docker.return_value = "bind true /private/unsafe"
    elif bad == "path":
        deployed.row["input"]["name"] = "../unsafe"
    elif bad == "fence":
        deployed.row["fence"] = True
    elif bad == "run":
        deployed.row["run"] = "unsafe"
    else:
        deployed.row["input"].update(name="capture-input.ts", format="mpegts")
    assert check.main(ARGS) == 3
    deployed.scan.assert_not_called()
    assert "unsafe" not in capsys.readouterr().err


@pytest.mark.parametrize("change", ["fence", "db", "api"])
def test_discard_if_snapshot_changes(
    deployed: Mock, change: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def change_state(*args: object, **kwargs: object) -> dict[str, str]:
        if change == "fence":
            deployed.row["fence"] += 1
        elif change == "db":
            deployed.target.return_value = "other-db"
        else:
            deployed.inventory.return_value = {"api": "other", "collector": "collector"}
        return {"status": "OK"}

    deployed.scan.side_effect = change_state
    assert check.main(ARGS) == 3
    assert not capsys.readouterr().out


@pytest.mark.parametrize(
    "args",
    [[], ARGS + ARGS, [*ARGS[:-1], "0"], ["--detected-at", "2026-12-27T11:08:00", *ARGS[2:]]],
)
def test_require_exact_selector(deployed: Mock, args: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        check.main(args)
    assert exc.value.code == 2
    deployed.gate.assert_not_called()
