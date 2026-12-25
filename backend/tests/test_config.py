from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from finintel.config.loader import ConfigLoadError, ConfigRow, load_effective_settings
from finintel.config.models import Role
from finintel.config.snapshot import build_task_config_snapshot

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"


def environment(tmp_path: Path, *, password_required: bool = False) -> dict[str, str]:
    return {
        "FININTEL_CONFIG_DIR": str(CONFIG_DIR),
        "FININTEL_DB_HOST": "db",
        "FININTEL_DB_PORT": "5432",
        "FININTEL_DB_NAME": "finintel",
        "FININTEL_DB_USER": "finintel_app",
        "FININTEL_DB_PASSWORD_FILE": str(tmp_path / "db_app"),
        "FININTEL_SESSION_KEY_FILE": str(tmp_path / "session_key"),
        "FININTEL_PROVIDER_KEY_FILE": str(tmp_path / "provider_key"),
        "FININTEL_PASSWORD_HASH_FILE": str(tmp_path / "password_hash"),
        "FININTEL_PASSWORD_REQUIRED": str(password_required).lower(),
        "FININTEL_PUBLIC_ORIGIN": "http://localhost:8080",
        "FININTEL_ALLOWED_HOSTS": "localhost,127.0.0.1,::1",
        "FININTEL_ALLOWED_ORIGINS": "http://localhost:8080,http://127.0.0.1:8080",
        "FININTEL_MODE": "fake",
        "FININTEL_CAPTURE_ENABLED": "false",
        "FININTEL_PAID_CALLS_ENABLED": "false",
        "FININTEL_REMOTE_ENABLED": "false",
    }


def private_lan_environment(tmp_path: Path) -> dict[str, str]:
    env = environment(tmp_path, password_required=True)
    env.update(
        {
            "FININTEL_BIND": "192.168.100.151",
            "FININTEL_LAN_ENABLED": "true",
            "FININTEL_COOKIE_SECURE": "true",
            "FININTEL_PUBLIC_ORIGIN": "https://192.168.100.151:8080",
            "FININTEL_ALLOWED_HOSTS": "localhost,127.0.0.1,::1,192.168.100.151",
            "FININTEL_ALLOWED_ORIGINS": (
                "http://localhost:8080,http://127.0.0.1:8080,https://192.168.100.151:8080"
            ),
        }
    )
    return env


def test_yaml_defaults_are_versioned_and_fake_safe(tmp_path: Path) -> None:
    settings = load_effective_settings(
        role=Role.API,
        config_dir=CONFIG_DIR,
        environment=environment(tmp_path),
    )

    assert settings.defaults.version == "1.0"
    assert settings.runtime.mode == "fake"
    assert settings.runtime.capture_enabled is False
    assert settings.runtime.paid_calls_enabled is False
    assert settings.budget.daily_limit == 0
    assert settings.budget.monthly_limit == 0
    assert settings.access.password_required is False
    assert settings.access.lan_enabled is False
    assert settings.queues.executor.queue_schema == "procrastinate"


def test_precedence_is_safety_yaml_db_then_environment(tmp_path: Path) -> None:
    env = environment(tmp_path)
    env["FININTEL_DAILY_LIMIT"] = "3.00"
    settings = load_effective_settings(
        role=Role.API,
        config_dir=CONFIG_DIR,
        environment=env,
        database_rows=(
            ConfigRow(key="config.budget.daily_limit", value="1.00"),
            ConfigRow(key="config.budget.monthly_limit", value="10.00"),
        ),
    )

    assert settings.budget.daily_limit == 3
    assert settings.budget.monthly_limit == 10


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("FININTEL_CAPTURE_ENABLED", "true"),
        ("FININTEL_PAID_CALLS_ENABLED", "true"),
        ("FININTEL_REMOTE_ENABLED", "true"),
        ("FININTEL_ALLOWED_HOSTS", "localhost,*"),
        ("FININTEL_MODE", "real"),
    ],
)
def test_unsafe_environment_fails_closed(
    tmp_path: Path,
    key: str,
    value: str,
) -> None:
    env = environment(tmp_path)
    env[key] = value
    with pytest.raises(ConfigLoadError):
        load_effective_settings(
            role=Role.API,
            config_dir=CONFIG_DIR,
            environment=env,
        )


def test_legacy_private_http_is_rejected(tmp_path: Path) -> None:
    env = private_lan_environment(tmp_path)
    env["FININTEL_COOKIE_SECURE"] = "false"
    env["FININTEL_PUBLIC_ORIGIN"] = env["FININTEL_ALLOWED_ORIGINS"] = "http://192.168.100.151:8080"
    with pytest.raises(ConfigLoadError):
        load_effective_settings(role=Role.API, config_dir=CONFIG_DIR, environment=env)


def test_private_lan_mode_is_explicit_exact_and_password_protected(tmp_path: Path) -> None:
    settings = load_effective_settings(
        role=Role.API,
        config_dir=CONFIG_DIR,
        environment=private_lan_environment(tmp_path),
    )

    assert settings.access.lan_enabled is True
    assert settings.access.password_required is True
    assert settings.access.bind == "192.168.100.151"
    assert settings.access.public_origin == "https://192.168.100.151:8080"
    assert "192.168.100.151" in settings.access.allowed_hosts

    invalid_overrides = (
        ("FININTEL_PASSWORD_REQUIRED", "false"),
        ("FININTEL_LAN_ENABLED", "false"),
        ("FININTEL_COOKIE_SECURE", "false"),
        ("FININTEL_ALLOWED_ORIGINS", "https://192.168.100.151:8080,http://192.168.100.151:8080"),
        ("FININTEL_BIND", "127.0.0.1"),
        ("FININTEL_ALLOWED_HOSTS", "localhost,127.0.0.1,::1,0.0.0.0"),
        ("FININTEL_ALLOWED_HOSTS", "localhost,127.0.0.1,::1,8.8.8.8"),
        ("FININTEL_PUBLIC_ORIGIN", "http://192.168.100.152:8080"),
        (
            "FININTEL_ALLOWED_ORIGINS",
            "http://localhost:8080,http://127.0.0.1:8080",
        ),
    )
    for key, value in invalid_overrides:
        env = private_lan_environment(tmp_path)
        env[key] = value
        with pytest.raises(ConfigLoadError):
            load_effective_settings(
                role=Role.API,
                config_dir=CONFIG_DIR,
                environment=env,
            )


def test_unknown_database_config_and_negative_budget_fail_closed(tmp_path: Path) -> None:
    with pytest.raises(ConfigLoadError):
        load_effective_settings(
            role=Role.API,
            config_dir=CONFIG_DIR,
            environment=environment(tmp_path),
            database_rows=(ConfigRow(key="config.runtime.mode", value="real"),),
        )
    with pytest.raises(ConfigLoadError):
        load_effective_settings(
            role=Role.API,
            config_dir=CONFIG_DIR,
            environment=environment(tmp_path),
            database_rows=(ConfigRow(key="config.budget.daily_limit", value="-1"),),
        )


def test_unknown_yaml_field_and_illegal_concurrency_fail_closed(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    shutil.copytree(CONFIG_DIR, config_dir)
    defaults_path = config_dir / "defaults.yaml"
    defaults = yaml.safe_load(defaults_path.read_text(encoding="utf-8"))
    defaults["unexpected"] = True
    defaults_path.write_text(yaml.safe_dump(defaults, sort_keys=False), encoding="utf-8")
    env = environment(tmp_path)
    env["FININTEL_CONFIG_DIR"] = str(config_dir)
    with pytest.raises(ConfigLoadError):
        load_effective_settings(
            role=Role.API,
            config_dir=config_dir,
            environment=env,
        )

    defaults.pop("unexpected")
    defaults_path.write_text(yaml.safe_dump(defaults, sort_keys=False), encoding="utf-8")
    queues_path = config_dir / "runtime/queues.yaml"
    queues = yaml.safe_load(queues_path.read_text(encoding="utf-8"))
    queues["queues"]["capture"]["concurrency"] = 0
    queues_path.write_text(yaml.safe_dump(queues, sort_keys=False), encoding="utf-8")
    with pytest.raises(ConfigLoadError):
        load_effective_settings(
            role=Role.API,
            config_dir=config_dir,
            environment=env,
        )


def test_missing_required_deployment_values_fail_closed(tmp_path: Path) -> None:
    env = environment(tmp_path)
    del env["FININTEL_DB_PASSWORD_FILE"]
    with pytest.raises(ConfigLoadError):
        load_effective_settings(
            role=Role.API,
            config_dir=CONFIG_DIR,
            environment=env,
        )


def test_task_config_snapshot_is_deterministic_and_non_executable(tmp_path: Path) -> None:
    settings = load_effective_settings(
        role=Role.API,
        config_dir=CONFIG_DIR,
        environment=environment(tmp_path),
    )
    first = build_task_config_snapshot(
        settings,
        semantic_inputs={"content_id": "abc", "version_id": "def"},
        stage="analysis",
        config_signature="config-v1",
    )
    second = build_task_config_snapshot(
        settings,
        semantic_inputs={"content_id": "abc", "version_id": "def"},
        stage="analysis",
        config_signature="config-v1",
    )

    assert first.snapshot_hash == second.snapshot_hash
    assert first.payload["runtime_mode"] == "fake"
    assert first.payload["config_policy_hash"] == settings.policy_hash


def test_collector_password_is_role_scoped(tmp_path: Path) -> None:
    env = environment(tmp_path)
    env["FININTEL_COLLECTOR_DB_PASSWORD_FILE"] = str(tmp_path / "db_collector")
    with pytest.raises(ConfigLoadError):
        load_effective_settings(role=Role.API, environment=env)
    del env["FININTEL_SESSION_KEY_FILE"]
    del env["FININTEL_PROVIDER_KEY_FILE"]
    del env["FININTEL_PASSWORD_HASH_FILE"]
    env["FININTEL_PLATFORM_KEY_FILE"] = str(tmp_path / "platform_key")
    settings = load_effective_settings(role=Role.COLLECTOR, environment=env)
    assert settings.deployment.collector_db_password_file == tmp_path / "db_collector"
    del env["FININTEL_COLLECTOR_DB_PASSWORD_FILE"]
    with pytest.raises(ConfigLoadError):
        load_effective_settings(role=Role.COLLECTOR, environment=env)


def test_collector_compose_mounts() -> None:
    services = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text())["services"]
    for name, service in services.items():
        volumes = service.get("volumes", [])
        sockets = [
            item for item in volumes if isinstance(item, str) and item.startswith("auth_socket:")
        ]
        assert bool(sockets) == (name in {"api", "collector"})
        if name == "api":
            assert sockets == ["auth_socket:/run/finintel-auth:ro"]
        mounts = {mount["source"] for mount in service.get("secrets", [])}
        assert ("db_collector" in mounts) == (name in {"db", "collector"})
        assert ("platform_key" in mounts) == (name == "collector")
        env = service.get("environment", {})
        assert ("FININTEL_COLLECTOR_DB_PASSWORD_FILE" in env) == (name == "collector")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("FININTEL_PASSWORD_REQUIRED", "false"),
        ("FININTEL_BIND", "0.0.0.0"),
        ("FININTEL_ALLOWED_HOSTS", "192.168.100.151,192.168.100.152"),
        ("FININTEL_ALLOWED_ORIGINS", "http://192.168.100.151:8080,http://192.168.100.151:8888"),
        ("FININTEL_COOKIE_SECURE", "true"),
        ("FININTEL_REMOTE_ENABLED", "true"),
    ],
)
def test_private_http_rejects_unsafe_overrides(tmp_path: Path, key: str, value: str) -> None:
    env = private_lan_environment(tmp_path)
    env["FININTEL_LAN_HTTP_ENABLED"] = "true"
    env["FININTEL_COOKIE_SECURE"] = "false"
    env["FININTEL_PUBLIC_ORIGIN"] = env["FININTEL_ALLOWED_ORIGINS"] = "http://192.168.100.151:8080"
    env[key] = value
    with pytest.raises(ConfigLoadError):
        load_effective_settings(role=Role.API, config_dir=CONFIG_DIR, environment=env)


def test_live_asr_requires_explicit_worker_scope_and_budget(tmp_path: Path) -> None:
    env = environment(tmp_path)
    env.pop("FININTEL_SESSION_KEY_FILE")
    env.pop("FININTEL_PASSWORD_HASH_FILE")
    env.update(
        {
            "FININTEL_MODE": "live_asr",
            "FININTEL_PAID_CALLS_ENABLED": "true",
            "FININTEL_ASR_API_KEY_FILE": str(tmp_path / "asr_key"),
            "FININTEL_ASR_SESSIONS": "00000000-0000-0000-0000-000000000001",
            "FININTEL_ASR_RATE_PER_HOUR": "0.78",
            "FININTEL_ASR_PRICE_VERSION": "fixture",
            "FININTEL_DAILY_LIMIT": "1",
            "FININTEL_MONTHLY_LIMIT": "2",
        }
    )
    settings = load_effective_settings(role=Role.WORKER, config_dir=CONFIG_DIR, environment=env)
    assert settings.runtime.paid_calls_enabled
    assert len(settings.deployment.asr_sessions) == 1
    for field in (
        "FININTEL_ASR_API_KEY_FILE",
        "FININTEL_ASR_SESSIONS",
        "FININTEL_ASR_RATE_PER_HOUR",
        "FININTEL_DAILY_LIMIT",
        "FININTEL_PAID_CALLS_ENABLED",
    ):
        with pytest.raises(ConfigLoadError):
            load_effective_settings(
                role=Role.WORKER,
                config_dir=CONFIG_DIR,
                environment={key: val for key, val in env.items() if key != field},
            )
    with pytest.raises(ConfigLoadError):
        load_effective_settings(role=Role.API, config_dir=CONFIG_DIR, environment=env)

    next_live = json.dumps(
        {
            "creator_id": "00000000-0000-0000-0000-000000000002",
            "creator_name": "测试",
            "account_id": "00000000-0000-0000-0000-000000000003",
            "platform": "douyin",
            "room_id": "123",
            "armed_after": "2026-12-20T10:00:00+00:00",
            "limit_cny": "2",
        }
    )
    with pytest.raises(ConfigLoadError):
        load_effective_settings(
            role=Role.WORKER,
            config_dir=CONFIG_DIR,
            environment={**env, "FININTEL_ASR_NEXT_LIVE": next_live},
        )
    recurring = json.dumps({"session_id": "account", "limit_cny": "20", "max_calls": 300})
    account_env = {
        **env,
        "FININTEL_ASR_ACCOUNTS": "true",
        "FININTEL_CORRECTION_PILOT": recurring,
        "FININTEL_READING_LAYOUT_PILOT": recurring,
    }
    with pytest.raises(ConfigLoadError):
        load_effective_settings(role=Role.WORKER, config_dir=CONFIG_DIR, environment=account_env)
    del account_env["FININTEL_ASR_SESSIONS"]
    del account_env["FININTEL_DAILY_LIMIT"]
    del account_env["FININTEL_MONTHLY_LIMIT"]
    assert load_effective_settings(
        role=Role.WORKER, config_dir=CONFIG_DIR, environment=account_env
    ).deployment.asr_accounts
    configured_account = load_effective_settings(
        role=Role.WORKER,
        config_dir=CONFIG_DIR,
        environment={**account_env, "FININTEL_ANALYSIS_PILOT": recurring},
    )
    assert configured_account.deployment.analysis_pilot
    assert configured_account.deployment.analysis_pilot.session_id == "account"
    del account_env["FININTEL_READING_LAYOUT_PILOT"]
    with pytest.raises(ConfigLoadError):
        load_effective_settings(role=Role.WORKER, config_dir=CONFIG_DIR, environment=account_env)
    env.pop("FININTEL_ASR_SESSIONS")
    env["FININTEL_ASR_NEXT_LIVE"] = next_live
    settings = load_effective_settings(role=Role.WORKER, config_dir=CONFIG_DIR, environment=env)
    assert settings.deployment.asr_next_live is not None
    assert settings.deployment.asr_next_live.limit_cny == 2
    follow = json.dumps({"session_id": "next_live", "limit_cny": "0.2", "max_calls": 4})
    armed = {**env, "FININTEL_CORRECTION_PILOT": follow, "FININTEL_READING_LAYOUT_PILOT": follow}
    automatic = load_effective_settings(role=Role.WORKER, config_dir=CONFIG_DIR, environment=armed)
    for stage in (automatic.deployment.correction_pilot, automatic.deployment.reading_layout_pilot):
        assert stage is not None
        assert stage.session_id == "next_live"
    del armed["FININTEL_ASR_NEXT_LIVE"]
    armed["FININTEL_ASR_SESSIONS"] = "00000000-0000-0000-0000-000000000001"
    with pytest.raises(ConfigLoadError):
        load_effective_settings(role=Role.WORKER, config_dir=CONFIG_DIR, environment=armed)
    correction = json.dumps(
        {
            "session_id": "00000000-0000-0000-0000-000000000001",
            "limit_cny": "1",
            "max_calls": 10,
            "price_version": "fixture",
            "input_per_million": "2",
            "output_per_million": "8",
        }
    )
    enabled = load_effective_settings(
        role=Role.WORKER,
        config_dir=CONFIG_DIR,
        environment={
            **env,
            "FININTEL_CORRECTION_PILOT": correction,
            "FININTEL_ASR_PREPROCESSING": "gain-v1",
        },
    )
    assert enabled.deployment.correction_pilot is not None
    assert enabled.deployment.correction_pilot.max_calls == 10
    assert "auto_apply" not in enabled.deployment.correction_pilot.model_dump()
    assert enabled.deployment.asr_preprocessing == "gain-v1"
    managed_env = {
        key: val
        for key, val in env.items()
        if key
        not in {
            "FININTEL_ASR_API_KEY_FILE",
            "FININTEL_ASR_RATE_PER_HOUR",
            "FININTEL_ASR_PRICE_VERSION",
        }
    }
    managed_env["FININTEL_CORRECTION_PILOT"] = json.dumps(
        {
            "session_id": "00000000-0000-0000-0000-000000000001",
            "limit_cny": "1",
            "max_calls": 10,
        }
    )
    managed = load_effective_settings(
        role=Role.WORKER, config_dir=CONFIG_DIR, environment=managed_env
    )
    assert managed.deployment.asr_api_key_file is None
    assert managed.deployment.correction_pilot is not None
    assert managed.deployment.correction_pilot.price_version is None
    assert managed.deployment.analysis_pilot is None
    single = {
        **managed_env,
        "FININTEL_ASR_SESSIONS": armed["FININTEL_ASR_SESSIONS"],
        "FININTEL_ANALYSIS_PILOT": managed_env["FININTEL_CORRECTION_PILOT"],
    }
    del single["FININTEL_ASR_NEXT_LIVE"]
    configured = load_effective_settings(
        role=Role.WORKER, config_dir=CONFIG_DIR, environment=single
    )
    analysis = configured.deployment.analysis_pilot
    assert analysis
    assert (analysis.session_id,) == configured.deployment.asr_sessions
    for invalid in (
        {**managed_env, "FININTEL_ANALYSIS_PILOT": single["FININTEL_ANALYSIS_PILOT"]},
        {**single, "FININTEL_ASR_SESSIONS": "00000000-0000-0000-0000-000000000002"},
        {**single, "FININTEL_ANALYSIS_PILOT": recurring},
        {**single, "FININTEL_ANALYSIS_PILOT": follow},
    ):
        with pytest.raises(ConfigLoadError):
            load_effective_settings(role=Role.WORKER, config_dir=CONFIG_DIR, environment=invalid)
    with pytest.raises(ConfigLoadError):
        load_effective_settings(
            role=Role.API,
            config_dir=CONFIG_DIR,
            environment={**environment(tmp_path), "FININTEL_CORRECTION_PILOT": correction},
        )


def test_live_asr_worker_heartbeat_requires_matching_explicit_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from finintel.healthcheck import _check_fake
    from finintel.heartbeat import write_heartbeat

    path = tmp_path / "heartbeat.json"
    monkeypatch.setenv("FININTEL_HEARTBEAT_FILE", str(path))
    monkeypatch.setenv("FININTEL_MODE", "live_asr")
    monkeypatch.setenv("FININTEL_PAID_CALLS_ENABLED", "true")
    write_heartbeat(
        path,
        role="worker",
        runtime_mode="live_asr",
        capture_enabled=False,
        paid_calls_enabled=True,
        business_runtime="ready",
    )
    assert _check_fake(Role.WORKER)["status"] == "ready"
    monkeypatch.setenv("FININTEL_PAID_CALLS_ENABLED", "false")
    with pytest.raises(RuntimeError, match="runtime mode mismatch"):
        _check_fake(Role.WORKER)
