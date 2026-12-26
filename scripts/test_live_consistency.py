"""只使用内存模拟容器、重启和版本错配。"""

import subprocess
from unittest.mock import patch

import check_live_consistency as check
import pytest


def test_digest_mismatch_and_missing_output() -> None:
    name = "recording/retirement"
    expected = {name: "1" * 64}
    path = "/app/src/finintel/" + name + ".py"
    with patch.object(
        check,
        "docker",
        side_effect=["1" * 64 + "  " + path, "2" * 64 + "  " + path, ""],
    ):
        assert not check.mismatches("fixture", expected)
        assert check.mismatches("fixture", expected) == [name]
        with pytest.raises(ValueError, match="完整"):
            check.mismatches("fixture", expected)


def test_all_services_checked_even_if_one_missing() -> None:
    inventory = {name: name for name in check.SERVICES}
    with (
        patch.object(check, "git", return_value=b"0" * 40),
        patch.object(check, "target"),
        patch.object(check, "inventory", return_value=inventory) as listed,
        patch.object(check, "mismatches", return_value=[]) as inspect,
    ):
        assert check.verify("HEAD") == 0
        inspect.side_effect = [subprocess.CalledProcessError(1, "fixture")] + [[]] * 5
        assert check.verify("HEAD") == 1
        assert inspect.call_count == 12
        inspect.side_effect = None
        listed.side_effect = [inventory, {**inventory, "worker": "recreated"}]
        with pytest.raises(ValueError, match="替换"):
            check.verify("HEAD")


def test_duplicate_and_missing_services_are_not_healthy() -> None:
    rows = ["a" * 12 + " " + name for name in check.SERVICES]
    with patch.object(
        check, "docker", side_effect=["\n".join(rows[:-1]), "\n".join(rows + [rows[0]])]
    ):
        with pytest.raises(ValueError, match="缺少"):
            check.inventory()
        with pytest.raises(ValueError, match="唯一"):
            check.inventory()
