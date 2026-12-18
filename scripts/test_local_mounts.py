"""仅使用临时模拟目录，验证部署前拒绝失效挂载。"""

from pathlib import Path
from typing import Any

import pytest
from check_local_mounts import DATA, SECRETS, expected


class TestMounts:
    @pytest.fixture(autouse=True)
    def prepare(self, tmp_path: Path) -> None:
        self.root = tmp_path.resolve()
        self.keys = self.root / "secrets/finintel-demo"
        self.data = self.root / "data/finintel-demo"
        for path in (self.keys, self.data):
            path.mkdir(mode=0o700, parents=True)
        for name in DATA["worker"]:
            (self.data / name).mkdir(mode=0o750)
        self.config: dict[str, Any] = {
            "name": "finintel-demo",
            "services": {},
            "volumes": {"pgdata": {"name": "finintel-demo_pgdata"}},
            "secrets": {},
        }
        self.services = self.config["services"]
        for role, keys in SECRETS.items():
            for name in keys:
                file = self.keys / name
                if not file.exists():
                    file.write_text("test")
                    file.chmod(0o400)
                self.config["secrets"][name] = {"file": str(file)}
            self.services[role] = {
                "secrets": [{"source": key, "target": key} for key in keys],
                "volumes": [
                    {
                        "type": "bind",
                        "source": str(self.data / name),
                        "target": "/data/" + name,
                        "read_only": role in ("api", "recover"),
                    }
                    for name in DATA.get(role, set())
                ],
            }
        self.services["db"]["volumes"].append(
            {"type": "volume", "source": "pgdata", "target": "/var/lib/postgresql/data"}
        )

    def test_valid(self) -> None:
        mounts = expected(self.config, self.root)
        assert mounts["api"]["/data/media"] == (str(self.data / "media"), True)

    def test_missing(self) -> None:
        (self.keys / "db_app").unlink()
        with pytest.raises(FileNotFoundError):
            expected(self.config, self.root)

    def test_wrong_mode(self) -> None:
        (self.keys / "session_key").chmod(0o644)
        with pytest.raises(ValueError, match="私有权限错误"):
            expected(self.config, self.root)

    def test_legacy_path(self) -> None:
        self.config["secrets"]["db_app"]["file"] = "/private/tmp/obsolete/db_app"
        with pytest.raises(ValueError, match="凭据源不匹配"):
            expected(self.config, self.root)

    def test_media_symlink(self) -> None:
        (self.data / "media").rmdir()
        (self.data / "media").symlink_to(self.data / "backups")
        with pytest.raises(ValueError, match="数据目录缺失"):
            expected(self.config, self.root)

    def test_wrong_pg_volume(self) -> None:
        self.config["volumes"]["pgdata"]["name"] = "empty"
        with pytest.raises(ValueError, match="不能切换"):
            expected(self.config, self.root)

    def test_extra_tmp_mount(self) -> None:
        self.services["worker"]["volumes"].append(
            {"type": "bind", "source": "/private/tmp/obsolete", "target": "/legacy"}
        )
        with pytest.raises(ValueError, match="工作区外"):
            expected(self.config, self.root)

    def test_empty_key(self) -> None:
        key = self.keys / "db_admin"
        key.unlink()
        key.touch(mode=0o400)
        with pytest.raises(ValueError, match="空凭据"):
            expected(self.config, self.root)

    def test_key_scope(self) -> None:
        self.services["api"]["secrets"].append(
            {"source": "platform_key", "target": "platform_key"}
        )
        with pytest.raises(ValueError, match="额外凭据"):
            expected(self.config, self.root)

    def test_writable_api(self) -> None:
        self.services["api"]["volumes"][0]["read_only"] = False
        with pytest.raises(ValueError, match="读写模式"):
            expected(self.config, self.root)
