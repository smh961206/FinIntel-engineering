from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest

from finintel.secret_store.crypto import (
    AADContext,
    CredentialCipher,
    CredentialDecryptionError,
    EncryptedSecret,
)
from finintel.secret_store.files import SecretFileError, read_private_text
from finintel.secret_store.keys import KeyRing


def write_keyring(path: Path, key_ids: tuple[str, ...] = ("v1",)) -> KeyRing:
    payload = {
        "version": "1.0",
        "active_key_id": key_ids[0],
        "keys": [
            {
                "key_id": key_id,
                "key": base64.urlsafe_b64encode((index + 1).to_bytes(1, "big") * 32).decode(),
            }
            for index, key_id in enumerate(key_ids)
        ],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    path.chmod(0o400)
    return KeyRing.from_file(path)


def test_aes_gcm_round_trip_unique_nonce_and_rotation(tmp_path: Path) -> None:
    ring = write_keyring(tmp_path / "provider_key", ("v1", "v2"))
    cipher = CredentialCipher(ring)
    context = AADContext("install", "record", "provider-api-key")

    first = cipher.seal(b"secret-one", context)
    second = cipher.seal(b"secret-two", context)

    assert first.nonce != second.nonce
    assert first.key_id == "v1"
    assert cipher.open(first, context) == b"secret-one"
    assert cipher.open(second, context) == b"secret-two"

    rotated = CredentialCipher(ring.with_active_key("v2")).seal(b"rotated", context)
    assert rotated.key_id == "v2"
    assert CredentialCipher(ring).open(rotated, context) == b"rotated"


def test_tamper_wrong_key_and_wrong_aad_fail_without_plaintext(tmp_path: Path) -> None:
    cipher = CredentialCipher(write_keyring(tmp_path / "provider_key"))
    context = AADContext("install", "record", "provider-api-key")
    envelope = cipher.seal(b"sensitive", context)

    tampered = EncryptedSecret.model_validate(
        {
            "format_version": envelope.format_version,
            "key_id": envelope.key_id,
            "nonce": base64.urlsafe_b64encode(envelope.nonce).decode(),
            "ciphertext": base64.urlsafe_b64encode(
                bytes([envelope.ciphertext[0] ^ 1]) + envelope.ciphertext[1:]
            ).decode(),
        }
    )
    with pytest.raises(CredentialDecryptionError, match="authentication failed"):
        cipher.open(tampered, context)
    with pytest.raises(CredentialDecryptionError, match="authentication failed"):
        cipher.open(envelope, AADContext("install", "other-record", "provider-api-key"))

    wrong_ring = write_keyring(tmp_path / "other_key", ("v1",))
    # Same key-id but different key material.
    document = json.loads((tmp_path / "other_key").read_text(encoding="utf-8"))
    document["keys"][0]["key"] = base64.urlsafe_b64encode(b"\xff" * 32).decode()
    (tmp_path / "other_key").chmod(0o600)
    (tmp_path / "other_key").write_text(json.dumps(document), encoding="utf-8")
    (tmp_path / "other_key").chmod(0o400)
    with pytest.raises(CredentialDecryptionError, match="authentication failed"):
        CredentialCipher(KeyRing.from_file(tmp_path / "other_key")).open(envelope, context)
    assert wrong_ring.active_key_id == "v1"


def test_secret_files_require_exact_private_modes_and_regular_files(tmp_path: Path) -> None:
    secret = tmp_path / "session_key"
    secret.write_text("value", encoding="utf-8")
    secret.chmod(0o400)
    assert read_private_text(secret) == "value"

    secret.chmod(0o444)
    with pytest.raises(SecretFileError):
        read_private_text(secret)

    secret.chmod(0o440)
    assert read_private_text(secret) == "value"

    symlink = tmp_path / "link"
    os.symlink(secret, symlink)
    with pytest.raises(SecretFileError):
        read_private_text(symlink)
