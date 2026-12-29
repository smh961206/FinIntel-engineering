import asyncio
import base64
import json
import sys
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import managed_credentials as managed
import pytest
from finintel.ai.service_runtime import SharedCredentialVersion
from finintel.secret_store.crypto import (
    AADContext,
    CredentialCipher,
    CredentialDecryptionError,
)
from finintel.secret_store.keys import KeyRing, KeyRingDocument
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.fixture
def cipher() -> CredentialCipher:
    document = KeyRingDocument.model_validate(
        {
            "active_key_id": "fixture",
            "keys": [
                {
                    "key_id": "fixture",
                    "key": base64.urlsafe_b64encode(bytes(32)).decode(),
                }
            ],
        }
    )
    return CredentialCipher(KeyRing(document))


def seal(
    provider: str, payload: bytes, cipher: CredentialCipher, installation: str
) -> SharedCredentialVersion:
    ref = uuid4()
    context = AADContext(installation, str(ref), f"external-provider:{provider}")
    return SharedCredentialVersion(
        revision=1,
        published_at=datetime.now(UTC),
        credential_ref=ref,
        envelope=cipher.seal(payload, context).to_storage().decode(),
    )


@pytest.mark.parametrize(
    ("provider", "fields"),
    [
        ("deepseek", {"API Key": "dummy-key"}),
        ("hithink", {"API Key": "dummy-key"}),
        ("tushare", {"Pro Token": "dummy-token"}),
        (
            "longbridge",
            {
                "Access Token": "dummy-token",
                "App Secret": "dummy-secret",
                "App Key": "dummy-key",
            },
        ),
    ],
)
def test_published_only(
    provider: managed.Provider, fields: dict[str, str], cipher: CredentialCipher
) -> None:
    installation = str(uuid4())
    payload = fields["API Key"] if provider == "deepseek" else json.dumps(fields)
    version = seal(provider, payload.encode(), cipher, installation)
    db = AsyncMock(spec=AsyncSession)
    rows = MagicMock()
    db.execute.return_value = rows
    rows.tuples.return_value.all.return_value = [
        ("installation.id", {"uuid": installation}),
        (
            f"external_services.credentials.{provider}.published",
            version.model_dump(mode="json"),
        ),
    ]
    result = asyncio.run(managed.published_fields(db, cipher, provider))
    assert {k: v.get_secret_value() for k, v in result.items()} == fields
    assert "dummy" not in repr(result)
    with pytest.raises(CredentialDecryptionError):
        managed.open_fields(provider, version, cipher, str(uuid4()))
    rows.tuples.return_value.all.return_value = []
    with pytest.raises(ValueError, match="缺少"):
        asyncio.run(managed.published_fields(db, cipher, provider))


def test_reject_cross_provider_and_incomplete_group(cipher: CredentialCipher) -> None:
    installation = str(uuid4())
    version = seal("longbridge", b'{"App Key":"dummy"}', cipher, installation)
    with pytest.raises(ValueError, match="完整填写"):
        managed.open_fields("longbridge", version, cipher, installation)
    with pytest.raises(CredentialDecryptionError):
        managed.open_fields("tushare", version, cipher, installation)


@pytest.mark.parametrize(
    ("provider", "flag", "ledger"),
    [
        ("deepseek", "--approved-20261217-search4-fetch4-cny0.04", "LEDGER"),
        ("hithink", "--approved-20261217-free-eight", "LEDGER"),
        ("hithink", "--approved-20261217-disclosure-five", "FOLLOWUP"),
        ("longbridge", "--approved-20261217-free-ten", "LEDGER"),
        ("longbridge", "--approved-20261217-reports-four", "REPORT_LEDGER"),
        ("tushare", "--approved-20261217-free-seven", "LEDGER"),
    ],
)
def test_gate_before_credentials(
    provider: str,
    flag: str,
    ledger: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = import_module(f"{provider}_probe")
    path = tmp_path / "ledger"
    monkeypatch.setattr(probe, ledger, path)
    unavailable = AsyncMock(side_effect=ValueError("凭据不可用"))
    monkeypatch.setattr(probe, "managed_credentials", unavailable)
    monkeypatch.setattr(
        probe.httpx, "AsyncClient", MagicMock(side_effect=AssertionError("禁止请求"))
    )
    monkeypatch.setattr(sys, "argv", ["probe"])
    assert asyncio.run(probe.main()) == 2
    monkeypatch.setattr(sys, "argv", ["probe", flag])
    path.touch()
    assert asyncio.run(probe.main()) == 2
    unavailable.assert_not_awaited()
    monkeypatch.setattr(probe, ledger, tmp_path / "new")
    with pytest.raises(ValueError, match="凭据不可用"):
        asyncio.run(probe.main())
    unavailable.assert_awaited_once_with(provider)
    assert not (tmp_path / "new").exists()
