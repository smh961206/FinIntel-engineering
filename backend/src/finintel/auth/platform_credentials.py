"""Collector 专用凭证存储。平台复验由调用者在事务外完成。"""

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import text

from finintel.auth.nickname import VerifiedNickname
from finintel.db.session import Database
from finintel.secret_store.crypto import (
    AADContext,
    CredentialCipher,
    CredentialDecryptionError,
    EncryptedSecret,
)

type Platform = Literal["bilibili", "douyin"]


@dataclass(frozen=True, slots=True)
class ActiveCredential:
    platform: Platform
    id: UUID
    key_id: str = field(repr=False)
    ciphertext: bytes = field(repr=False)
    state: str
    checked_at: datetime | None


class PlatformCredentialStore:
    def __init__(self, database: Database, cipher: CredentialCipher, installation_id: str) -> None:
        if not installation_id.strip():
            raise ValueError("缺少安装标识")
        self._database = database
        self._cipher = cipher
        self._installation_id = installation_id

        self._names: dict[Platform, tuple[bytes, VerifiedNickname]] = {}

    def display_name(self, platform: Platform, ciphertext: bytes) -> str | None:
        entry = self._names.get(platform)
        if entry and entry[0] == hashlib.sha256(ciphertext).digest():
            return entry[1].masked
        return None

    def _remember(
        self, platform: Platform, ciphertext: bytes, nickname: VerifiedNickname | None
    ) -> None:
        if nickname:
            self._names[platform] = (hashlib.sha256(ciphertext).digest(), nickname)
        else:
            self._names.pop(platform, None)

    def _context(self, record_id: UUID) -> AADContext:
        return AADContext(self._installation_id, str(record_id), "platform-storage-state")

    async def active(self, platform: Platform) -> ActiveCredential | None:
        async with self._database.session() as session:
            row = (
                await session.execute(
                    text("""
                    SELECT id, key_id, ciphertext, state, checked_at
                    FROM finintel.platform_credentials
                    WHERE platform = :platform AND revoked_at IS NULL
                """),
                    {"platform": platform},
                )
            ).one_or_none()
        if row is None:
            return None
        return ActiveCredential(
            platform, row.id, row.key_id, row.ciphertext, row.state, row.checked_at
        )

    def decrypt(self, credential: ActiveCredential) -> bytes:
        envelope = EncryptedSecret.from_storage(credential.ciphertext)
        if envelope.key_id != credential.key_id:
            raise CredentialDecryptionError("凭证密钥标识不一致")
        return self._cipher.open(envelope, self._context(credential.id))

    async def record_check(
        self,
        expected: ActiveCredential,
        state: Literal["VALID", "EXPIRED", "UNREADABLE", "UNKNOWN"],
        *,
        nickname: VerifiedNickname | None = None,
    ) -> bool:
        """迟到复验不能覆盖已撤销、已更新或另一轮已确认的状态。"""
        async with self._database.session() as session, session.begin():
            saved = (
                await session.scalar(
                    text("""
                    UPDATE finintel.platform_credentials
                    SET state=:state, checked_at=clock_timestamp()
                    WHERE id=:id AND platform=:platform AND revoked_at IS NULL
                      AND ciphertext=:expected AND checked_at IS NOT DISTINCT FROM :checked
                    RETURNING id
                """),
                    {
                        "id": expected.id,
                        "platform": expected.platform,
                        "state": state,
                        "expected": expected.ciphertext,
                        "checked": expected.checked_at,
                    },
                )
                is not None
            )

        if saved:
            self._remember(
                expected.platform, expected.ciphertext, nickname if state == "VALID" else None
            )
        return saved

    async def commit_auth(
        self,
        platform: Platform,
        expected: ActiveCredential | None,
        *,
        scan_id: UUID | None = None,
        verified_state: bytes | None = None,
        nickname: VerifiedNickname | None = None,
    ) -> bool:
        """确认复验过的扫码结果，或在未提供扫码参数时撤销本地授权。"""
        if expected and expected.platform != platform:
            raise ValueError("凭证平台不匹配")
        if (scan_id is None) != (verified_state is None) or verified_state == b"":
            raise ValueError("扫码会话与复验结果必须同时提供")
        record_id = expected.id if expected else None
        envelope = None
        if verified_state:
            record_id = record_id or uuid4()
            envelope = self._cipher.seal(verified_state, self._context(record_id))
        async with self._database.session() as db, db.begin():
            saved = (
                await db.scalar(
                    text("""
                SELECT finintel.commit_platform_auth(
                    :platform,:scan,:id,:old,:new,:key)
            """),
                    {
                        "platform": platform,
                        "scan": scan_id,
                        "id": record_id,
                        "old": expected.ciphertext if expected else None,
                        "new": envelope.to_storage() if envelope else None,
                        "key": envelope.key_id if envelope else None,
                    },
                )
                is True
            )
        if saved:
            self._remember(
                platform, envelope.to_storage() if envelope else b"", nickname if envelope else None
            )
        return saved

    async def save_verified(
        self, platform: Platform, storage_state: bytes, *, expected: ActiveCredential | None
    ) -> bool:
        """只保存已复验状态。返回 False 时丢弃迟到结果，重新读取。"""
        if not storage_state or (expected is not None and expected.platform != platform):
            raise ValueError("凭证为空或平台不匹配")
        record_id = expected.id if expected else uuid4()
        envelope = self._cipher.seal(storage_state, self._context(record_id))
        params: dict[str, object] = {
            "id": record_id,
            "platform": platform,
            "ciphertext": envelope.to_storage(),
            "key_id": envelope.key_id,
        }
        if expected is None:
            statement = text("""
                INSERT INTO finintel.platform_credentials
                    (id, platform, ciphertext, key_id, state, checked_at)
                VALUES (:id, :platform, :ciphertext, :key_id, 'VALID', now())
                ON CONFLICT (platform) WHERE revoked_at IS NULL DO NOTHING
                RETURNING id
            """)
        else:
            params["expected"] = expected.ciphertext
            statement = text("""
                UPDATE finintel.platform_credentials
                SET ciphertext=:ciphertext, key_id=:key_id, state='VALID', checked_at=now()
                WHERE id=:id AND platform=:platform AND revoked_at IS NULL
                  AND ciphertext=:expected
                RETURNING id
            """)
        async with self._database.session() as session, session.begin():
            return await session.scalar(statement, params) is not None

    async def revoke(self, expected: ActiveCredential) -> bool:
        """仅撤销本地记录，保留原密文。"""
        async with self._database.session() as session, session.begin():
            return (
                await session.scalar(
                    text("""
                    UPDATE finintel.platform_credentials
                    SET state='REVOKED', revoked_at=now()
                    WHERE id=:id AND platform=:platform AND revoked_at IS NULL
                      AND ciphertext=:expected
                    RETURNING id
                """),
                    {
                        "id": expected.id,
                        "platform": expected.platform,
                        "expected": expected.ciphertext,
                    },
                )
                is not None
            )
