from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from finintel_poc03 import stage_b3_auth
from finintel_poc03.auth import EncryptedStorageStateStore
from finintel_poc03.models import ErrorCode, Platform, PlatformError
from finintel_poc03.platform_session import (
    KEY_ID,
    LoginRun,
    SessionAuthorization,
    SessionResult,
    SessionSource,
    SessionStateStatus,
    ensure_authorized_session,
)


def _run(tmp_path: Path) -> LoginRun:
    return LoginRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/target-sec-uid",
        credential_id="credential-1",
        state_dir=tmp_path / "sessions",
        key_file=tmp_path / "douyin.key",
        output_dir=tmp_path / "output",
        approval_reference="offline-test",
        timeout_s=1,
    )


def _store(run: LoginRun) -> EncryptedStorageStateStore:
    run.key_file.write_bytes(bytes(range(32)))
    return EncryptedStorageStateStore(
        root=run.state_dir,
        platform=run.platform,
        credential_id=run.credential_id,
        key_id=KEY_ID,
        key=run.key_file.read_bytes(),
    )


def _valid_auth() -> dict[str, object]:
    return {
        "status": "VALID",
        "platform": "douyin",
        "platform_creator_id": "target-sec-uid",
        "identity_label": "target creator",
        "auth_verified_by": "offline fixture",
    }


def test_valid_saved_session_is_reused_without_qr(tmp_path: Path) -> None:
    run = _run(tmp_path)
    store = _store(run)
    store.save(
        {
            "cookies": [{"name": "sessionid", "value": "stored-secret", "domain": ".douyin.com"}],
            "origins": [],
        }
    )
    qr_calls = 0

    def should_not_scan() -> SessionAuthorization | None:
        nonlocal qr_calls
        qr_calls += 1
        raise AssertionError("valid saved state must not open QR authorization")

    result = ensure_authorized_session(
        run,
        validate=_valid_auth,
        authorize_with_qr=should_not_scan,
    )

    assert qr_calls == 0
    assert result.source == SessionSource.STORED
    assert result.state_reused is True
    assert result.initial_state_status == SessionStateStatus.STORED
    assert result.storage_state["cookies"][0]["value"] == "stored-secret"
    assert "stored-secret" not in repr(result.auth)
    assert "stored-secret" not in repr(result)


def test_missing_session_is_saved_only_after_successful_qr_auth(tmp_path: Path) -> None:
    run = _run(tmp_path)
    state = {
        "cookies": [{"name": "sessionid", "value": "new-secret", "domain": ".douyin.com"}],
        "origins": [],
    }
    qr_calls = 0

    def scan() -> SessionAuthorization:
        nonlocal qr_calls
        qr_calls += 1
        return SessionAuthorization(
            identity={"platform_creator_id": "target-sec-uid"},
            storage_state=state,
        )

    def validate_after_save() -> dict[str, object]:
        persisted = EncryptedStorageStateStore(
            root=run.state_dir,
            platform=run.platform,
            credential_id=run.credential_id,
            key_id=KEY_ID,
            key=run.key_file.read_bytes(),
        ).load()
        assert persisted["cookies"][0]["value"] == "new-secret"
        return _valid_auth()

    result = ensure_authorized_session(
        run,
        validate=validate_after_save,
        authorize_with_qr=scan,
    )

    assert qr_calls == 1
    assert result.source == SessionSource.QR_SCAN
    assert result.initial_state_status == SessionStateStatus.MISSING
    assert result.qr_scan_used is True
    assert result.storage_state["cookies"][0]["value"] == "new-secret"


def test_expired_saved_session_is_replaced_after_qr_auth(tmp_path: Path) -> None:
    run = _run(tmp_path)
    store = _store(run)
    store.save(
        {
            "cookies": [{"name": "sessionid", "value": "old-secret", "domain": ".douyin.com"}],
            "origins": [],
        }
    )
    validation_count = 0

    def validate() -> dict[str, object]:
        nonlocal validation_count
        validation_count += 1
        if validation_count == 1:
            raise PlatformError(ErrorCode.AUTH_EXPIRED, "expired", retryable=False)
        assert store.load()["cookies"][0]["value"] == "new-secret"
        return _valid_auth()

    def scan() -> SessionAuthorization:
        return SessionAuthorization(
            identity={"platform_creator_id": "target-sec-uid"},
            storage_state={
                "cookies": [{"name": "sessionid", "value": "new-secret", "domain": ".douyin.com"}]
            },
        )

    result = ensure_authorized_session(run, validate=validate, authorize_with_qr=scan)

    assert result.source == SessionSource.QR_SCAN
    assert result.initial_state_status == SessionStateStatus.EXPIRED
    assert store.load()["cookies"][0]["value"] == "new-secret"


def test_failed_qr_auth_preserves_previous_encrypted_state(tmp_path: Path) -> None:
    run = _run(tmp_path)
    store = _store(run)
    store.save(
        {
            "cookies": [{"name": "sessionid", "value": "old-secret", "domain": ".douyin.com"}],
            "origins": [],
        }
    )

    def expired() -> dict[str, object]:
        raise PlatformError(ErrorCode.AUTH_EXPIRED, "expired", retryable=False)

    def fail_scan() -> SessionAuthorization:
        raise TimeoutError("scan timed out")

    with pytest.raises(TimeoutError):
        ensure_authorized_session(run, validate=expired, authorize_with_qr=fail_scan)

    assert store.load()["cookies"][0]["value"] == "old-secret"


def test_failed_post_scan_validation_restores_previous_encrypted_state(tmp_path: Path) -> None:
    run = _run(tmp_path)
    store = _store(run)
    store.save(
        {
            "cookies": [{"name": "sessionid", "value": "old-secret", "domain": ".douyin.com"}],
            "origins": [],
        }
    )
    validation_count = 0

    def validate() -> dict[str, object]:
        nonlocal validation_count
        validation_count += 1
        raise PlatformError(ErrorCode.AUTH_EXPIRED, "expired", retryable=False)

    def scan() -> SessionAuthorization:
        return SessionAuthorization(
            identity={"platform_creator_id": "target-sec-uid"},
            storage_state={
                "cookies": [{"name": "sessionid", "value": "new-secret", "domain": ".douyin.com"}]
            },
        )

    with pytest.raises(PlatformError):
        ensure_authorized_session(run, validate=validate, authorize_with_qr=scan)

    assert validation_count == 2
    assert store.load()["cookies"][0]["value"] == "old-secret"


def test_transient_validation_error_does_not_trigger_qr(tmp_path: Path) -> None:
    run = _run(tmp_path)
    store = _store(run)
    store.save(
        {
            "cookies": [{"name": "sessionid", "value": "stored-secret", "domain": ".douyin.com"}],
            "origins": [],
        }
    )

    def network_error() -> dict[str, object]:
        raise PlatformError(ErrorCode.NETWORK_ERROR, "temporary network error", retryable=True)

    def should_not_scan() -> SessionAuthorization:
        raise AssertionError("network errors must not be treated as expired credentials")

    with pytest.raises(PlatformError) as error:
        ensure_authorized_session(
            run,
            validate=network_error,
            authorize_with_qr=should_not_scan,
        )

    assert error.value.code == ErrorCode.NETWORK_ERROR
    assert store.load()["cookies"][0]["value"] == "stored-secret"


def test_permission_denial_does_not_trigger_qr_or_replace_saved_state(tmp_path: Path) -> None:
    run = _run(tmp_path)
    store = _store(run)
    store.save(
        {
            "cookies": [{"name": "sessionid", "value": "stored-secret", "domain": ".douyin.com"}],
            "origins": [],
        }
    )
    original_ciphertext = store.path.read_bytes()
    qr_calls = 0

    def permission_denied() -> dict[str, object]:
        raise PlatformError(
            ErrorCode.PERMISSION_DENIED,
            "restricted target",
            retryable=False,
        )

    def should_not_scan() -> SessionAuthorization | None:
        nonlocal qr_calls
        qr_calls += 1
        raise AssertionError("permission denial must not be treated as expired credentials")

    with pytest.raises(PlatformError) as error:
        ensure_authorized_session(
            run,
            validate=permission_denied,
            authorize_with_qr=should_not_scan,
        )

    assert error.value.code == ErrorCode.PERMISSION_DENIED
    assert qr_calls == 0
    assert store.path.read_bytes() == original_ciphertext
    assert store.load()["cookies"][0]["value"] == "stored-secret"


def test_unreadable_saved_session_is_recovered_by_qr(tmp_path: Path) -> None:
    run = _run(tmp_path)
    store = _store(run)
    store.root.mkdir(parents=True, exist_ok=True)
    store.path.write_text("not an encrypted envelope", encoding="utf-8")
    qr_calls = 0

    def scan() -> SessionAuthorization:
        nonlocal qr_calls
        qr_calls += 1
        return SessionAuthorization(
            identity={"platform_creator_id": "target-sec-uid"},
            storage_state={
                "cookies": [{"name": "sessionid", "value": "recovered", "domain": ".douyin.com"}]
            },
        )

    def validate() -> dict[str, object]:
        assert store.load()["cookies"][0]["value"] == "recovered"
        return _valid_auth()

    result = ensure_authorized_session(run, validate=validate, authorize_with_qr=scan)

    assert qr_calls == 1
    assert result.initial_state_status == SessionStateStatus.UNREADABLE
    assert result.source == SessionSource.QR_SCAN


def test_concurrent_session_bootstrap_uses_one_qr_flow(tmp_path: Path) -> None:
    run = _run(tmp_path)
    qr_started = threading.Event()
    allow_qr_completion = threading.Event()
    second_started = threading.Event()
    qr_calls = 0
    results: list[SessionResult] = []

    def scan() -> SessionAuthorization:
        nonlocal qr_calls
        qr_calls += 1
        qr_started.set()
        assert allow_qr_completion.wait(2)
        return SessionAuthorization(
            identity={"platform_creator_id": "target-sec-uid"},
            storage_state={
                "cookies": [{"name": "sessionid", "value": "shared", "domain": ".douyin.com"}]
            },
        )

    def bootstrap() -> None:
        results.append(
            ensure_authorized_session(
                run,
                validate=_valid_auth,
                authorize_with_qr=scan,
            )
        )

    def second_bootstrap() -> None:
        second_started.set()
        bootstrap()

    first = threading.Thread(target=bootstrap)
    first.start()
    assert qr_started.wait(2)
    second = threading.Thread(target=second_bootstrap)
    second.start()
    assert second_started.wait(2)
    time.sleep(0.05)
    assert qr_calls == 1
    allow_qr_completion.set()
    first.join(2)
    second.join(2)

    assert not first.is_alive()
    assert not second.is_alive()
    assert qr_calls == 1
    assert {result.source for result in results} == {
        SessionSource.STORED,
        SessionSource.QR_SCAN,
    }


def test_login_entrypoint_reuses_saved_session_without_qr(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = _run(tmp_path)
    _store(run).save(
        {
            "cookies": [{"name": "sessionid", "value": "reused", "domain": ".douyin.com"}],
            "origins": [],
        }
    )
    monkeypatch.setattr(stage_b3_auth, "validate_session", lambda _run: _valid_auth())
    monkeypatch.setattr(
        stage_b3_auth,
        "authorize_with_qr",
        lambda _run: (_ for _ in ()).throw(AssertionError("QR must not be called")),
    )

    result_path = stage_b3_auth.login(run)
    payload = result_path.read_text(encoding="utf-8")

    assert '"auth_source": "STORED"' in payload
    assert '"state_reused": true' in payload
    assert not (run.output_dir / f"{run.platform.value}-qr.png").exists()
