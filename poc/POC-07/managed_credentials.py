"""仅在获准的探针运行环境内读取已发布凭据，不初始化安装标识或回写加载状态。"""

import json
from typing import Literal
from uuid import UUID

from finintel.ai.service_runtime import (
    FINANCIAL_PROVIDERS,
    FinancialCredentialWrite,
    FinancialProvider,
    SharedCredentialVersion,
    open_shared_credential,
)
from finintel.app_runtime import database_url
from finintel.config.loader import load_effective_settings
from finintel.config.models import Role
from finintel.db.models import Setting
from finintel.db.session import Database, DatabaseSettings
from finintel.secret_store.crypto import AADContext, CredentialCipher, EncryptedSecret
from finintel.secret_store.files import read_private_text
from finintel.secret_store.keys import KeyRing
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

type Provider = FinancialProvider | Literal["deepseek"]


def open_fields(
    provider: Provider,
    version: SharedCredentialVersion,
    cipher: CredentialCipher,
    installation: str,
) -> dict[str, SecretStr]:
    if provider == "deepseek":
        fields = {"API Key": open_shared_credential(version, cipher, installation)}
    else:
        context = AADContext(
            installation, str(version.credential_ref), f"external-provider:{provider}"
        )
        payload = cipher.open(
            EncryptedSecret.from_storage(version.envelope.encode()), context
        )
        fields = FinancialCredentialWrite(
            provider=provider,
            base_revision=version.revision,
            fields=json.loads(payload),
        ).fields
    for secret in fields.values():
        value = secret.get_secret_value()
        if not value or not value.isascii() or not value.isprintable() or " " in value:
            raise ValueError("探针凭据格式无效")
    return fields


async def published_fields(
    db: AsyncSession, cipher: CredentialCipher, provider: Provider
) -> dict[str, SecretStr]:
    if provider not in ("deepseek", *FINANCIAL_PROVIDERS):
        raise ValueError("探针未登记")
    key = f"external_services.credentials.{provider}.published"
    rows = dict(
        (
            await db.execute(
                select(Setting.key, Setting.value).where(
                    Setting.key.in_(("installation.id", key))
                )
            )
        )
        .tuples()
        .all()
    )
    if key not in rows or "installation.id" not in rows:
        raise ValueError("缺少安装标识或已发布凭据")
    installation = str(UUID(str(rows["installation.id"]["uuid"])))
    return open_fields(
        provider,
        SharedCredentialVersion.model_validate(rows[key]),
        cipher,
        installation,
    )


async def managed_credentials(provider: Provider) -> dict[str, SecretStr]:
    # 独立探针只需 Worker 角色的数据库连接与供应商密钥环，不启动消费者。
    settings = load_effective_settings(role=Role.WORKER)
    deployment = settings.deployment
    if deployment.provider_key_file is None:
        raise ValueError("缺少供应商密钥环")
    cipher = CredentialCipher(KeyRing.from_file(deployment.provider_key_file))
    password = read_private_text(deployment.database_password_file)
    database = Database(
        DatabaseSettings(database_url(settings, password), pool_size=1, max_overflow=0)
    )
    try:
        async with database.session_factory.begin() as db:
            await db.execute(text("SET TRANSACTION READ ONLY"))
            return await published_fields(db, cipher, provider)
    finally:
        await database.dispose()
