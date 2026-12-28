"""只使用离线传输与独立本地事务，不接真实供应商。"""

import asyncio

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.exc import OperationalError

from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.errors import FailureStage, ProviderCallError
from finintel.call_diagnostics import code_for, failure_label
from finintel.db.local_retry import TextInFlight, local_transaction
from finintel.runtime.worker import _publication_reason
from test_real_correction import _chat_request, _pilot


@pytest.mark.parametrize(
    ("problem", "code", "sent"),
    [
        (httpx.ConnectTimeout("secret"), "CHAT_CONNECT_TIMEOUT", False),
        (httpx.PoolTimeout("secret"), "CHAT_POOL_TIMEOUT", False),
        (httpx.ConnectError("secret"), "CORRECTION_CONNECT_FAILED", False),
        (httpx.ReadTimeout("secret"), "CHAT_READ_TIMEOUT", True),
        (httpx.WriteTimeout("secret"), "CHAT_WRITE_TIMEOUT", True),
        (httpx.RemoteProtocolError("secret"), "CHAT_PROTOCOL_ERROR", True),
        (httpx.ReadError("secret"), "CHAT_NETWORK_ERROR", True),
        (b'{"secret":', "CHAT_INVALID_JSON", True),
        (b'{"secret":0}', "CHAT_INVALID_SCHEMA", True),
        (b"x" * 1048577, "CHAT_BODY_LIMIT", True),
    ],
)
def test_call_boundaries(problem: Exception | bytes, code: str, sent: bool) -> None:
    async def run() -> None:
        calls = 0

        def respond(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if isinstance(problem, Exception):
                raise problem
            return httpx.Response(200, content=problem)

        provider = DeepSeekCorrectionProvider(
            SecretStr("fixture"), _pilot(), transport=httpx.MockTransport(respond)
        )
        try:
            with pytest.raises(ProviderCallError) as failed:
                await provider.complete(_chat_request())
            error = failed.value
            assert calls == 1
            assert error.code == code
            assert (error.stage == FailureStage.AFTER_SEND) == sent
            assert not sent or (error.cost_unknown and not error.retryable)
            assert code_for(code + ": secret") == code
            assert code_for("secret") is None
            note = failure_label({"reason": code + ": secret"})
            assert note
            assert "secret" not in note
        finally:
            await provider.close()

    asyncio.run(run())


class Conflict(Exception):
    sqlstate = "40P01"


def test_independent_publish_and_fence() -> None:
    async def run() -> None:
        calls: list[int] = []

        async def close(index: int) -> int:
            calls.append(index)
            tries = 0

            @local_transaction
            async def publish() -> int:
                nonlocal tries
                tries += 1
                if index == 0 and tries == 1:
                    err = OperationalError("private", {}, Conflict())
                    assert _publication_reason(err) == "PUBLISH_DEADLOCK"
                    raise err
                if index == 1 and tries == 1:
                    raise TextInFlight()
                return tries

            return await publish()

        assert await asyncio.gather(*(close(n) for n in range(3))) == [2, 2, 1]
        assert sorted(calls) == [0, 1, 2]
        for error in (
            ValueError(),
            OperationalError("private", {}, Conflict(), connection_invalidated=True),
            asyncio.CancelledError(),
        ):
            count = 0

            @local_transaction
            async def abort(error: BaseException = error) -> None:
                nonlocal count
                count += 1
                raise error

            with pytest.raises(type(error)):
                await abort()
            assert count == 1

    asyncio.run(run())


def test_runtime_distribution() -> None:
    from finintel.runtime.live_diagnostics import distribution

    assert distribution([]) == (0, None, None)
    assert distribution([float(n) for n in range(20, 0, -1)]) == (20, 19, 20)
