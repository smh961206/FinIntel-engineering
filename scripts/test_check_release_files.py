"""M0-03 · API / Web 只读核验。仅合成文件和独立临时锁，禁止连接服务。"""

from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path

import check_release_files as release
import pytest
from check_live_recovery import OTHER_SERVICES

LAN = "192.168.87.12:8080"
LOOP = release.LOOPBACK
OVERRIDE = 'services:\n  web:\n    ports: !override\n      - "127.0.0.1:8080:8080"\n'


def write(path: Path, obj: object) -> None:
    path.write_text(json.dumps(obj))


class Pair:
    def __init__(self, root: Path, service: str) -> None:
        self.name = service
        self.previous, self.package = root / "old", root / "new"
        self.prefix, dest = release.TARGETS[service]
        self.file = "index.html" if service == "web" else "finintel/entrypoints/auth_api.py"
        self.old, self.new = [p / "snapshot" / self.prefix for p in (self.previous, self.package)]
        for bundle, path, version in (
            (self.previous, self.old, "a"),
            (self.package, self.new, "b"),
        ):
            (path / self.file).parent.mkdir(parents=True)
            (bundle / "revision").write_text(version * 40)
            self.replace(bundle, path, version.encode())
        self.instances = {
            k: [f"{i:064x}", "sha256:" + "a" * 64, "2026-12-28T00:00:00Z", "0", "b" * 64]
            for i, k in enumerate(sorted(OTHER_SERVICES | {"collector"}), 1)
        }
        write(self.package / "before.json", self.instances)
        for phase, path in (("overlay", self.new), ("rollback", self.old)):
            v = {"type": "bind", "source": str(path), "target": dest, "read_only": True}
            write(
                self.package / f"{service}.{phase}.json", {"services": {service: {"volumes": [v]}}}
            )
        self.observed: release.Json = {
            "mount": {"Destination": dest, "Type": "bind", "RW": False, "Source": str(self.old)},
            "files": {self.file: release.digest(b"a")},
            "instances": deepcopy(self.instances),
        }
        if service == "web":
            self.observed["network"] = {
                "original": [LOOP, LAN],
                "observed": [LAN, LOOP],
                "lan_present": True,
                "external_clients": 0,
            }
            (self.package / "web.loopback.yaml").write_text(OVERRIDE)
        write(self.package / "before-manifest.json", {service: self.observed["files"]})

    def replace(self, root: Path, source: Path, data: bytes) -> None:
        (source / self.file).write_bytes(data)
        write(root / "manifest.json", {f"{self.prefix}/{self.file}": release.digest(data)})

    def switch(self, *, rollback: bool = False) -> None:
        src = self.old if rollback else self.new
        self.observed["mount"]["Source"] = str(src)
        self.observed["files"] = {self.file: release.digest((src / self.file).read_bytes())}
        row = self.observed["instances"][self.name]
        row[0] = ("d" if rollback else "c") * 64
        row[2] = "2026-12-28T00:01:00Z"
        row[4] = ("b" if rollback else "d") * 64

    def check(
        self, phase: str = "before", *, expect: str | None = None, allow: bool = False
    ) -> release.Json:
        return release.verify(
            self.name,
            phase,
            self.package,
            self.previous,
            self.observed,
            expect=expect,
            allow_loopback=allow,
        )


@pytest.fixture(params=["api", "web"])
def pair(tmp_path: Path, request: pytest.FixtureRequest) -> Pair:
    return Pair(tmp_path.resolve(), request.param)


def test_forward_repeat_and_rollback(pair: Pair) -> None:
    result = pair.check()
    assert result["changed"] == 1
    assert not result["duplicate"]
    pair.switch()
    assert pair.check()["duplicate"]
    assert pair.check("after", expect=result["seal"])["seal"] == result["seal"]
    pair.switch(rollback=True)
    assert not pair.check("restored", expect=result["seal"])["duplicate"]
    with pytest.raises(release.Refused):
        pair.check("after", expect=result["seal"])


def test_relabelled_identical_package_is_not_an_update(pair: Pair) -> None:
    pair.replace(pair.package, pair.new, b"a")
    assert pair.check()["duplicate"]


@pytest.mark.parametrize(
    "change", ["source", "rollback", "extra", "missing", "alias", "linked", "nested"]
)
def test_file_drift(pair: Pair, change: str) -> None:
    path = pair.new / pair.file
    if change == "source":
        path.write_bytes(b"changed")
    elif change == "rollback":
        (pair.old / pair.file).write_bytes(b"changed")
    elif change == "extra":
        (pair.new / "unexpected").touch()
    elif change == "missing":
        path.unlink()
    elif change == "linked":
        (pair.package / "copy").hardlink_to(path)
    elif change == "nested":
        (pair.new / "nested").symlink_to(pair.old, target_is_directory=True)
    else:
        other = pair.package / "alias"
        path.rename(other)
        path.symlink_to(other)
    with pytest.raises(release.Refused):
        pair.check()


@pytest.mark.parametrize("side", ["candidate", "previous", "revision"])
def test_rewritten_manifest_or_version_after_preflight(pair: Pair, side: str) -> None:
    seal = pair.check()["seal"]
    if side == "candidate":
        pair.replace(pair.package, pair.new, b"changed")
    elif side == "previous":
        pair.replace(pair.previous, pair.old, b"changed")
        write(
            pair.package / "before-manifest.json",
            {pair.name: {pair.file: release.digest(b"changed")}},
        )
    else:
        (pair.package / "revision").write_text("d" * 40)
    pair.switch()
    with pytest.raises(release.Refused):
        pair.check("after", expect=seal)


@pytest.mark.parametrize(
    "change",
    [
        "restart",
        "image",
        "peer",
        "startup",
        "mount",
        "content",
        "readonly",
        "identity",
        "unchanged_mount",
        "service",
    ],
)
def test_drift_cannot_be_reported_as_success(pair: Pair, change: str) -> None:
    seal = pair.check()["seal"]
    pair.switch()
    obs = pair.observed
    row = obs["instances"][pair.name]
    if change == "restart":
        row[3] = "1"
    elif change == "image":
        row[1] = "sha256:" + "e" * 64
    elif change == "peer":
        obs["instances"]["collector"][4] = "e" * 64
    elif change == "startup":
        row[2] = "2026-12-27T12:00:00Z"
    elif change == "mount":
        obs["mount"]["Source"] = str(pair.previous)
    elif change == "content":
        obs["files"].clear()
    elif change == "readonly":
        obs["mount"]["RW"] = True
    elif change == "identity":
        row[0] = pair.instances[pair.name][0]
    elif change == "unchanged_mount":
        row[4] = pair.instances[pair.name][4]
    else:
        obs["instances"]["unexpected"] = obs["instances"].pop("db")
    with pytest.raises(release.Refused):
        pair.check("after", expect=seal)


def test_lock_contention_and_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lock = tmp_path.resolve() / "private.lock"
    lock.touch(mode=0o600)
    monkeypatch.setattr(release, "LOCK", lock)
    with (
        release.release_lock(),
        pytest.raises(release.Refused, match="持锁"),
        release.release_lock(),
    ):
        pytest.fail("并发进入")
    with release.release_lock():
        assert lock.read_bytes() == b""
    replacement = lock.with_suffix(".new")
    replacement.touch(mode=0o600)
    with pytest.raises(release.Refused, match="变化"), release.release_lock():
        replacement.replace(lock)


@pytest.mark.parametrize("attack", ["symlink", "hardlink", "writable", "fifo"])
def test_lock_alias(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, attack: str) -> None:
    root = tmp_path.resolve()
    lock = root / "private.lock"
    other = root / "dummy"
    other.touch(mode=0o600)
    if attack == "symlink":
        lock.symlink_to(other)
    elif attack == "hardlink":
        lock.hardlink_to(other)
    elif attack == "fifo":
        os.mkfifo(lock)
    else:
        lock.touch()
        lock.chmod(0o666)
    monkeypatch.setattr(release, "LOCK", lock)
    with pytest.raises(release.Refused), release.release_lock():
        pytest.fail("无效锁")


def test_lan_missing_requires_approval_and_no_clients(tmp_path: Path) -> None:
    p = Pair(tmp_path.resolve(), "web")
    net = p.observed["network"]
    net["lan_present"] = False
    with pytest.raises(release.Refused):
        p.check()
    for clients in [1, -1, None, False]:
        net["external_clients"] = clients
        with pytest.raises(release.Refused):
            p.check(allow=True)
    net["external_clients"] = 0
    result = p.check(allow=True)
    assert result["loopback_only"]
    p.switch()
    net["observed"] = [LOOP]
    p.check("after", expect=result["seal"], allow=True)
    p.switch(rollback=True)
    p.check("restored", expect=result["seal"], allow=True)
    net["lan_present"] = True
    with pytest.raises(release.Refused):
        p.check("restored", expect=result["seal"], allow=True)


@pytest.mark.parametrize(
    "address", ["0.0.0.0:8080", "8.8.8.8:8080", LOOP, "169.254.1.2:8080", "10.0.0.1:80"]
)
def test_unsafe_binding(tmp_path: Path, address: str) -> None:
    p = Pair(tmp_path.resolve(), "web")
    net = p.observed["network"]
    net["original"] = net["observed"] = [LOOP, address]
    with pytest.raises(release.Refused):
        p.check(allow=True)


def test_receipt_cli(
    pair: Pair, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lock = pair.package.parent / "temp.lock"
    lock.touch(mode=0o600)
    monkeypatch.setattr(release, "LOCK", lock)
    evidence = pair.package.parent / "observed.json"
    write(evidence, pair.observed)
    argv = [pair.name, "before", str(pair.package), str(pair.previous), str(evidence)]
    assert release.main(argv) == 0
    first = capsys.readouterr()
    assert str(pair.package) not in first.out
    seal = json.loads(first.out)["seal"]
    pair.switch()
    write(evidence, pair.observed)
    assert release.main(argv) == 2
    argv[1] = "after"
    assert release.main(argv) == 3
    assert release.main([*argv, "--expect", seal]) == 0
    capsys.readouterr()
    evidence.write_text('{"secret-canary":4,"secret-canary":5}')
    assert release.main(argv) == 3
    error = capsys.readouterr()
    assert "secret-canary" not in error.err
    assert not error.out


@pytest.mark.parametrize(
    "action", ["wrong_service", "read_write", "extra", "rollback", "malformed"]
)
def test_overlay_cannot_change_other_resources(pair: Pair, action: str) -> None:
    path = pair.package / f"{pair.name}.overlay.json"
    record = release.load(path)
    if action == "wrong_service":
        record["services"]["collector"] = record["services"].pop(pair.name)
    elif action == "read_write":
        record["services"][pair.name]["volumes"][0]["read_only"] = 1
    elif action == "extra":
        record["services"][pair.name]["ports"] = ["8080:8080"]
    elif action == "rollback":
        path = pair.package / f"{pair.name}.rollback.json"
    else:
        record["services"][pair.name]["volumes"] = []
    write(path, record)
    with pytest.raises(release.Refused):
        pair.check()


def test_loopback_only_cannot_expand(tmp_path: Path) -> None:
    pair = Pair(tmp_path.resolve(), "web")
    network = pair.observed["network"]
    network["original"] = [LOOP]
    network["observed"] = [LOOP]
    checked = pair.check()
    assert checked["loopback_only"]
    pair.switch()
    network["observed"] = [LOOP, LAN]
    with pytest.raises(release.Refused):
        pair.check("after", expect=checked["seal"])


def test_do_not_shrink_present_address_or_trust_tampered_override(tmp_path: Path) -> None:
    pair = Pair(tmp_path.resolve(), "web")
    network = pair.observed["network"]
    network["external_clients"] = 1
    assert not pair.check(allow=True)["loopback_only"]
    network.update(lan_present=False, external_clients=0)
    (pair.package / "web.loopback.yaml").write_text(OVERRIDE + '      - "0.0.0.0:8080:8080"\n')
    with pytest.raises(release.Refused):
        pair.check(allow=True)


def test_reject_drift_during_inspection(pair: Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    original = release.load

    def replaced(path: Path) -> release.Json:
        result = original(path)
        if path.name == "before.json":
            (pair.new / pair.file).write_bytes(b"changed-after-read")
        return result

    monkeypatch.setattr(release, "load", replaced)
    with pytest.raises(release.Refused):
        pair.check()


@pytest.mark.parametrize("replacement", [None, b"other", b"v1"])
def test_web_hashed_assets_remain_usable(tmp_path: Path, replacement: bytes | None) -> None:
    p = Pair(tmp_path.resolve(), "web")
    key = "assets/page-aB2_e90Q.js"
    for bundle, root, value in ((p.previous, p.old, b"v1"), (p.package, p.new, replacement)):
        if value is None:
            continue
        (root / "assets").mkdir()
        (root / key).write_bytes(value)
        manifest = release.load(bundle / "manifest.json")
        manifest[f"{p.prefix}/{key}"] = release.digest(value)
        write(bundle / "manifest.json", manifest)
    p.observed["files"][key] = release.digest(b"v1")
    write(p.package / "before-manifest.json", {"web": p.observed["files"]})
    if replacement == b"v1":
        assert p.check()["changed"] == 1
    else:
        with pytest.raises(release.Refused, match="旧版"):
            p.check()


def test_cli_uses_existing_lock_and_relative_paths(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = pair.package.parent
    monkeypatch.chdir(root)
    lock = root / "lock"
    monkeypatch.setattr(release, "LOCK", lock)
    write(root / "observed.json", pair.observed)
    args = [pair.name, "before", "new", "old", "observed.json"]
    assert release.main(args) == 3
    assert not lock.exists()
    lock.touch(mode=0o600)
    assert release.main(args) == 0
