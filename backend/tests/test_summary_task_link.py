from uuid import uuid4

from finintel.timeline.summary_view import published_summary


def _payload() -> dict[str, object]:
    block = {"heading": "核心摘要", "text": "总结正文", "anchor_ids": [str(uuid4())]}
    return {
        "view": {
            "session_id": str(uuid4()),
            "content_id": str(uuid4()),
            "version": "a" * 64,
            "partial": False,
            "simulated": False,
            "title": "正式总结",
            "brief": block,
            "sections": [block],
            "citations": [],
            "gaps": [],
            "transcribed_bps": 10000,
            "limitations": [],
        }
    }


def test_published_summary_returns_frozen_publisher_task() -> None:
    payload = _payload()
    task_id = uuid4()
    payload["task_id"] = str(task_id)

    assert published_summary(payload).task_id == task_id


def test_published_summary_keeps_legacy_report_unlinked() -> None:
    assert published_summary(_payload()).task_id is None
