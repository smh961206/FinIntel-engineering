"""显式 HTTP 替身验证单场任务、费用、发布与读取，不接触平台或供应商。"""

import asyncio
import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from pydantic import SecretStr
from sqlalchemy import func, select

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.budget import BudgetWaiting
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.service_runtime import (
    RuntimeServiceValues,
    SharedCredentialVersion,
    StoredRuntimeVersion,
)
from finintel.config.models import AnalysisPilot, CorrectionPilot
from finintel.db.models import LiveSession, PlatformAccount, SearchChunk, VersionCitation
from finintel.db.session import Database
from finintel.entrypoints.worker import build_application_worker
from finintel.live_documents import mount_documents
from finintel.runtime.config import load_runtime_config
from finintel.timeline.analysis import AnalysisHandler
from finintel.timeline.final_store import current
from finintel.timeline.live_window import next_window
from finintel.timeline.transcript_final import freeze_report, windows

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17")
def test_analysis_pipeline() -> None:
    from test_local_transcript import _run

    asyncio.run(_run(((0, 35000, "原始语句"), (35000, 41000, "第二句")), [], None, automatic=True))


async def automatic_report(
    database: Database, session: UUID, finals: list[dict[str, Any]], report: dict[str, Any]
) -> None:
    calls = []
    reply: dict[str, Any] = {}

    def chat(req: httpx.Request) -> httpx.Response:
        assert req.url.path.endswith("chat/completions")
        calls.append(json.loads(req.content)["model"])
        return httpx.Response(
            200,
            json={
                "id": f"analysis-{session}-{len(calls)}",
                "model": calls[-1],
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"decision": "final", "output": reply}, ensure_ascii=False
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
        )

    pilot = AnalysisPilot(session_id=session, limit_cny=Decimal("5"), max_calls=100)
    pricing = CorrectionPilot(
        session_id=session,
        limit_cny=Decimal("1"),
        max_calls=2,
        price_version="correction-fixture",
        input_per_million=Decimal("2"),
        output_per_million=Decimal("8"),
    )
    provider = DeepSeekCorrectionProvider(
        SecretStr("fixture"), pricing, transport=httpx.MockTransport(chat)
    )
    pro = DeepSeekCorrectionProvider(
        SecretStr("fixture"),
        pricing,
        model_id="deepseek-v4-pro",
        transport=httpx.MockTransport(chat),
    )
    now = datetime.now(UTC)
    config = StoredRuntimeVersion(
        key="deepseek.pro",
        revision=1,
        published_at=now,
        values=RuntimeServiceValues(
            endpoint="https://api.deepseek.com/chat/completions",
            model_id="deepseek-v4-pro",
            price_version="correction-fixture",
            input_per_million=Decimal("2"),
            output_per_million=Decimal("8"),
        ),
    )
    shared = SharedCredentialVersion(
        revision=1, published_at=now, credential_ref=uuid4(), envelope="fixture"
    )
    audio = DeepSeekASRProvider(
        ROOT,
        SecretStr("fixture"),
        rate_per_hour=FAKE_BUDGET_LIMITS.daily_limit / 10,
        price_version="fixture",
        transport=httpx.MockTransport(lambda _: httpx.Response(400)),
    )
    try:
        worker, stack = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(ROOT),
            config_dir=ROOT / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
            real_asr=audio,
            real_sessions=(session,),
            real_correction=provider,
            analysis_pilot=pilot,
            real_pro=pro,
            runtime_configs={"deepseek.pro": config},
            shared_credential=shared,
        )
        coverage = (await freeze_report(stack, session)).coverage
        handler = AnalysisHandler(stack, pilot)
        router = APIRouter()
        mount_documents(router, database)
        app = FastAPI()
        app.include_router(router)
        path = f"/contents/{coverage.content_id}/live-summary"

        async def execute(live: bool, partial: bool = False) -> None:
            task = await handler.scan(worker.runtime, live=live)
            assert task
            assert task == await handler.scan(worker.runtime, live=live)
            status = await worker.task_worker.execute(
                task_id=task, dispatch_generation=1, worker_id="offline-analysis"
            )
            assert status == ("completed:PARTIAL_SUCCESS" if partial else "completed:SUCCESS"), (
                status,
                len(calls),
                (await worker.runtime.get_task(task)).task.result_manifest.keys(),
            )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get(path)).status_code == 204
            by_id = {str(line.anchor_id): line.text for line in coverage.lines}
            count = 0
            while True:
                async with database.session() as db:
                    window = await next_window(db, session, simulated=False)
                if not window:
                    break
                assert count < len(by_id)
                reply = {
                    "base_version_ref": str(window.base) if window.base else None,
                    "operations": [
                        {
                            "op": "APPEND",
                            "local_key": f"a{i}",
                            "entry": {
                                "heading": "样本",
                                "summary": by_id[str(key)][:120],
                                "anchor_refs": [str(key)],
                                "state": "closed",
                            },
                        }
                        for i, key in enumerate(window.anchor_ids)
                    ],
                    "continuity_notes": [],
                }
                await execute(True)
                count += 1
            assert count
            assert (await client.get(path.replace("live-summary", "timeline"))).status_code == 200
            for page in finals:
                reply = page
                await execute(False)
                assert (await client.get(path)).status_code == 204
            reply = report
            await execute(False, coverage.partial)
            assert not await handler.scan(worker.runtime, live=False)
            response = await client.get(path)
            view = response.json()
            assert response.headers["etag"] == f'"{view["version"]}"'
            assert view["title"] == report["title"]
            assert not view["simulated"]
            assert view["partial"] == coverage.partial
            assert len(view["citations"]) == len(by_id)
            assert len(calls) == count + len(windows(coverage)) + 1
            assert calls[-1] == "deepseek-v4-pro"
            assert set(calls[:-1]) == {"deepseek-flash"}
            async with database.session() as db:
                doc, head = await current(db, session, coverage.content_id)
                assert doc
                assert head
                assert head.agent_run_id
                assert await db.scalar(
                    select(func.count())
                    .select_from(SearchChunk)
                    .where(SearchChunk.version_id == head.id)
                ) == 1 + len(report["sections"])
                assert await db.scalar(
                    select(func.count())
                    .select_from(VersionCitation)
                    .where(VersionCitation.version_id == head.id)
                ) == len(by_id)
            for cap, limit in ((Decimal("5"), len(calls)), (Decimal("0.00000001"), 100)):
                waiting = await stack.budgets.reserve(
                    request_key=str(uuid4()),
                    amount=Decimal("0.001"),
                    agent_run_id=head.agent_run_id,
                    analysis_content_cap=(coverage.content_id, cap, limit),
                )
                assert isinstance(waiting, BudgetWaiting)
                assert waiting.reason == "analysis_pilot_limit"
            async with database.session_factory.begin() as db:
                live = await db.get(LiveSession, session)
                assert live
                account = await db.get(PlatformAccount, live.account_id)
                assert account
                account.room_id = "456"
            from finintel.timeline.analysis import eligible

            async with database.session() as db:
                assert not await eligible(db, session)
            print("HTTP 替身增量、重建、总结、引用", count, len(finals), 1, len(by_id))
    finally:
        await pro.close()
        await provider.close()
        await audio.close()
