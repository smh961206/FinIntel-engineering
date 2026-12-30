"""固定 CI 和隔离验收锁夹具。"""

import fcntl
from pathlib import Path
from types import SimpleNamespace

import coord_fake as fake
import pytest
from coord_delivery import Blocked


def test_pin(tmp_path: Path) -> None:
    pin = tmp_path / "pin"
    sha = "1" * 40
    fake.pin(pin, sha, "a", "test-pin")
    for user, head, action in [
        ("a", sha, "fake-stage"),
        ("b", sha, "test-unpin"),
        ("a", "2" * 40, "test-unpin"),
    ]:
        with pytest.raises(Blocked):
            fake.pin(pin, head, user, action)
    fake.pin(pin, sha, "a", "test-unpin")
    assert not pin.exists()


def test_lock_and_replacement(tmp_path: Path) -> None:
    lock = tmp_path / "deploy.lock"
    lock.touch(mode=0o600)
    with lock.open() as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        with pytest.raises(Blocked), fake.exclusive(tmp_path):
            pytest.fail("锁定中")
    lock.rename(tmp_path / "old")
    lock.symlink_to(tmp_path / "old")
    with pytest.raises(OSError), fake.exclusive(tmp_path):
        pytest.fail("链接")


def test_gate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rev = "b" * 40
    git = {"rev-parse": rev, "status": ""}
    repo = SimpleNamespace(main=tmp_path)
    monkeypatch.setattr(fake.delivery, "git", lambda _, cmd, *args: git[cmd])
    for result in [(rev, False), ("c" * 40, True)]:
        monkeypatch.setattr(fake.ci, "last_ci", lambda result=result: result)
        with pytest.raises(Blocked):
            fake.passed(repo, rev)
    monkeypatch.setattr(fake.ci, "last_ci", lambda: (rev, True))
    fake.passed(repo, rev)
    git["status"] = " M docs"
    with pytest.raises(Blocked):
        fake.passed(repo, rev)


def test_candidate_pipeline():
    from contextlib import contextmanager

    sha = "a" * 40
    state = {"head": sha, "pass": True, "locked": False, "idle": True}
    calls = []
    saved = {}

    @contextmanager
    def gate():
        if state["locked"]:
            raise Blocked("锁定")
        calls.append("enter")
        try:
            yield
        finally:
            calls.append("leave")

    def build(rev, name, arch):
        calls.append("build-" + name)
        return {
            "service": name,
            "revision": rev,
            "platform": arch,
            "digest": "sha256:" + name[0] * 64 if name != "web" else "sha256:" + "f" * 64,
        }

    def promote(rev, images):
        assert calls[-1] == "enter"
        assert saved[rev] == images
        calls.append("promote")

    def run(cache=lambda _: None):
        return fake.advance(
            sha,
            lambda: state["head"],
            lambda: (sha, state["pass"]),
            cache,
            build,
            lambda name, digest: calls.append("smoke-" + name),
            lambda rev, images: saved.update({rev: images}),
            gate,
            lambda: state["idle"],
            promote,
        )

    assert run() == "promoted"
    assert calls.count("promote") == 1
    assert calls[:3] == ["build-backend", "build-collector", "build-web"]
    calls.clear()
    state["pass"] = False
    with pytest.raises(fake.Blocked):
        run()
    assert not calls
    state["pass"] = True
    state["head"] = "b" * 40
    with pytest.raises(fake.Blocked):
        run()
    assert not calls
    state["head"] = sha
    with pytest.raises(fake.Blocked):
        run(lambda name: build("d" * 40, name, "linux/amd64"))
    with pytest.raises(fake.Blocked):
        run(lambda name: build(sha, name, "linux/arm64"))
    state["locked"] = True
    with pytest.raises(fake.Blocked):
        run()
    state["locked"] = False
    state["idle"] = None
    with pytest.raises(fake.Blocked):
        run()
    assert "promote" not in calls
    assert calls[-1] == "leave"
