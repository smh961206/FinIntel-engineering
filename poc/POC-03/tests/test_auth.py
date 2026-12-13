from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from finintel_poc03.auth import AuthStateMachine, EncryptedStorageStateStore
from finintel_poc03.models import AuthState, Platform, QrState


class AuthStateTests(unittest.TestCase):
    def test_bilibili_and_douyin_state_machines(self) -> None:
        for platform in Platform:
            machine = AuthStateMachine(platform)
            machine.start_authorization()
            machine.update_qr(QrState.SCANNED, "QR_SCANNED")
            machine.update_qr(QrState.CONFIRMED, "USER_CONFIRMED")
            machine.confirm()
            self.assertEqual(machine.state, AuthState.VALID)
            machine.expire()
            self.assertEqual(machine.state, AuthState.EXPIRED)
            self.assertTrue(machine.transitions[-1].reason == "AUTH_EXPIRED")

    def test_qr_expiry_requires_new_authorization(self) -> None:
        machine = AuthStateMachine(Platform.BILIBILI)
        machine.start_authorization()
        machine.update_qr(QrState.EXPIRED, "QR_EXPIRED")
        self.assertEqual(machine.state, AuthState.EXPIRED)
        self.assertIsNone(machine.qr_state)
        with self.assertRaises(ValueError):
            machine.confirm()

    def test_permission_denial_does_not_revoke_valid_auth_state(self) -> None:
        machine = AuthStateMachine(Platform.DOUYIN)
        machine.start_authorization()
        machine.update_qr(QrState.CONFIRMED, "USER_CONFIRMED")
        machine.confirm()
        self.assertEqual(machine.state, AuthState.VALID)
        self.assertNotEqual(machine.state, AuthState.EXPIRED)


class StorageStateTests(unittest.TestCase):
    def test_encrypted_storage_state_contains_no_plaintext_cookie(self) -> None:
        with tempfile.TemporaryDirectory(prefix="poc03-auth-") as temporary:
            root = Path(temporary)
            store = EncryptedStorageStateStore(
                root=root,
                platform=Platform.BILIBILI,
                credential_id="credential-1",
                key_id="key-1",
                key=b"a" * 32,
            )
            state = {
                "cookies": [
                    {
                        "name": "SESSDATA",
                        "value": "fixture-secret-cookie-value",
                        "domain": ".bilibili.com",
                    }
                ],
                "origins": [],
            }
            envelope = store.save(state)
            encrypted_text = store.path.read_text(encoding="utf-8")
            self.assertEqual(envelope.key_id, "key-1")
            self.assertNotIn("fixture-secret-cookie-value", encrypted_text)
            self.assertNotIn("SESSDATA", encrypted_text)
            self.assertEqual(store.path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(store.load(), state)
            store.delete()
            self.assertFalse(store.path.exists())

    def test_wrong_key_id_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="poc03-auth-") as temporary:
            root = Path(temporary)
            store = EncryptedStorageStateStore(
                root,
                Platform.DOUYIN,
                "cred-2",
                "key-a",
                b"b" * 32,
            )
            store.save({"cookies": [], "origins": []})
            envelope = json.loads(store.path.read_text(encoding="utf-8"))
            self.assertEqual(envelope["platform"], "douyin")
            wrong = EncryptedStorageStateStore(
                root,
                Platform.DOUYIN,
                "cred-2",
                "key-b",
                b"b" * 32,
            )
            with self.assertRaises(ValueError):
                wrong.load()


if __name__ == "__main__":
    unittest.main()
