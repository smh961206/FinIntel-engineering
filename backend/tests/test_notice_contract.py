"""ADR-300 离线检查脱敏、数据契约及事件载荷。"""

import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from finintel.notice_api import Notification, NotificationHealth, NotificationPage
from finintel.notice_editorial import EditorialIssue
from finintel.notice_read import NotificationReadBatch, NotificationReadBatchRequest
from finintel.notices import Signal
from finintel.runtime.models import EventTopic, validate_payload

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "unsafe",
    [
        "https://example.invalid/check?signature=sample",
        "Cookie: fixture",
        "sessionid=fixture",
        "Authorization: fixture",
        "api_key: fixture",
        "Bearer fixture",
        "signed token = fixture",
        "多行原始错误\n堆栈",
    ],
)
def test_reject_sensitive_notice_fields(unsafe: str) -> None:
    signal = Signal("test", "AUTH_VERIFY", "critical", "等待验证", "请检查授权。", "auth")
    with pytest.raises(ValueError, match="通知字段无效"):
        replace(signal, body=unsafe)
    with pytest.raises(ValueError, match="通知字段无效"):
        replace(signal, title=unsafe)
    with pytest.raises(ValueError, match="通知字段无效"):
        replace(signal, key=unsafe)


@pytest.mark.parametrize(
    "topic", [EventTopic.NOTIFICATION_CREATED, EventTopic.NOTIFICATION_UPDATED]
)
def test_notice_event_rejects_business_content(topic: EventTopic) -> None:
    reference = {"resource_id": uuid4(), "revision": 2}
    validate_payload(topic, reference)
    with pytest.raises(ValidationError):
        validate_payload(topic, {**reference, "body": "敏感业务正文"})


def test_notice_api_samples_match_runtime_views() -> None:
    samples = json.loads((ROOT / "tests/contracts/api-examples.json").read_text(encoding="utf-8"))
    for model in (
        Notification,
        NotificationHealth,
        NotificationPage,
        EditorialIssue,
        NotificationReadBatchRequest,
        NotificationReadBatch,
    ):
        matching = [sample for sample in samples if sample["schema"] == model.__name__]
        assert matching
        for sample in matching:
            if sample["valid"]:
                view = model.model_validate(sample["data"])
                assert view.model_dump(mode="json") == sample["data"]
            else:
                with pytest.raises(ValidationError):
                    model.model_validate(sample["data"])
