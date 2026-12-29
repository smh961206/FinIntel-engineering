"""可热读的三项运行规则。不改静态队列、录制容量、供应商授权和计费策略。"""

from datetime import UTC, datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.config.models import EffectiveSettings
from finintel.db.models import AuditLog, Setting

RuntimeSettingKey = Literal["poll_seconds", "asr_per_session", "ai_retries"]
STORAGE_KEY = "system.runtime.v1"
POLL_SECONDS = 5
BOUNDS: dict[RuntimeSettingKey, tuple[int, int]] = {
    "poll_seconds": (POLL_SECONDS, 60),
    "asr_per_session": (1, 6),
    "ai_retries": (0, 3),
}


class UnreadableSettings(Exception):
    pass


class RuntimeSettingWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    key: RuntimeSettingKey
    value: int = Field(ge=0, le=60)
    base_revision: int = Field(ge=0)


class RuntimeSetting(BaseModel):
    key: RuntimeSettingKey
    value: int
    default_value: int
    minimum: int
    maximum: int


class RuntimeSettingChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: StrictInt = Field(ge=1)
    key: RuntimeSettingKey
    previous: StrictInt = Field(ge=0)
    value: StrictInt = Field(ge=0)
    changed_at: AwareDatetime


class RuntimeSettings(BaseModel):
    revision: int
    rules: list[RuntimeSetting]
    history: list[RuntimeSettingChange]


class StoredRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: StrictInt = Field(default=0, ge=0)
    values: dict[RuntimeSettingKey, StrictInt] = Field(default_factory=dict)
    history: list[RuntimeSettingChange] = Field(default_factory=list, max_length=8)


def rule_value(key: RuntimeSettingKey, raw: object, default: int) -> int:
    low, high = BOUNDS[key]
    return raw if type(raw) is int and low <= raw <= high else default


async def runtime_value(db: AsyncSession, key: RuntimeSettingKey, default: int) -> int:
    # 热路径按唯一键只取一个 JSON 数字。没有发布过、字段损坏时保留原服务默认值。
    raw = await db.scalar(select(Setting.value["values"][key]).where(Setting.key == STORAGE_KEY))
    return rule_value(key, raw, default)


def runtime_rules(settings: EffectiveSettings, doc: StoredRules) -> RuntimeSettings:
    limits = settings.queues.limits
    defaults: dict[RuntimeSettingKey, int] = {
        "poll_seconds": POLL_SECONDS,
        "asr_per_session": limits.asr_per_session,
        "ai_retries": max(0, limits.retry_max_attempts - 1),
    }
    rules = []
    for key, default in defaults.items():
        low, high = BOUNDS[key]
        if key == "ai_retries":
            high = min(high, default)
        if key == "asr_per_session":
            high = min(high, settings.queues.queues["realtime_asr"].concurrency)
        saved = doc.values.get(key)
        if saved is not None and saved != rule_value(key, saved, -1):
            raise UnreadableSettings("运行设置超出有效范围")
        rules.append(
            RuntimeSetting(
                key=key,
                value=default if saved is None else min(saved, high),
                default_value=default,
                minimum=low,
                maximum=high,
            )
        )
    return RuntimeSettings(revision=doc.revision, rules=rules, history=doc.history)


def parse_rules(value: object) -> StoredRules:
    try:
        return StoredRules.model_validate(value)
    except ValidationError:
        raise UnreadableSettings("运行设置读取失败") from None


async def read_rules(db: AsyncSession, settings: EffectiveSettings) -> RuntimeSettings:
    row = await db.scalar(select(Setting).where(Setting.key == STORAGE_KEY))
    return runtime_rules(settings, parse_rules(row.value) if row else StoredRules())


class StaleRevision(Exception):
    pass


async def update_rule(
    db: AsyncSession, settings: EffectiveSettings, body: RuntimeSettingWrite
) -> RuntimeSettings:
    await db.execute(
        insert(Setting)
        .values(key=STORAGE_KEY, value={})
        .on_conflict_do_nothing(index_elements=[Setting.key])
    )
    row = (
        await db.scalars(select(Setting).where(Setting.key == STORAGE_KEY).with_for_update())
    ).one()
    doc = parse_rules(row.value)
    if body.base_revision != doc.revision:
        raise StaleRevision
    current = runtime_rules(settings, doc)
    rule = next(r for r in current.rules if r.key == body.key)
    if not rule.minimum <= body.value <= rule.maximum:
        raise ValueError("超出可调整范围")
    if rule.value == body.value:
        return current
    change = RuntimeSettingChange(
        revision=doc.revision + 1,
        key=body.key,
        previous=rule.value,
        value=body.value,
        changed_at=datetime.now(UTC),
    )
    doc.revision = change.revision
    doc.values[body.key] = body.value
    doc.history = [change, *doc.history[:7]]
    row.value = doc.model_dump(mode="json")
    row.updated_at = func.clock_timestamp()
    db.add(
        AuditLog(
            actor="local",
            operation="system.runtime_published",
            object_id=row.id,
            changes=change.model_dump(mode="json"),
        )
    )
    return runtime_rules(settings, doc)
