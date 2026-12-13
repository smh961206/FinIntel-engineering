"""Long-running fake collector/worker/scheduler with no business side effects."""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Coroutine
from typing import Any

from finintel.app_runtime import RuntimeContext
from finintel.config.models import Role
from finintel.heartbeat import write_heartbeat


async def run_fake_service(role: Role) -> None:
    if role not in {Role.COLLECTOR, Role.WORKER, Role.SCHEDULER}:
        raise ValueError(f"unsupported fake service role: {role}")
    context = await RuntimeContext.build(role)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    def heartbeat() -> None:
        write_heartbeat(
            context.settings.deployment.heartbeat_file,
            role=role.value,
            runtime_mode=context.settings.runtime.mode,
            capture_enabled=context.settings.runtime.capture_enabled,
            paid_calls_enabled=context.settings.runtime.paid_calls_enabled,
        )

    try:
        await context.database.ping()
        heartbeat()
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=5)
            except TimeoutError:
                await context.database.ping()
                heartbeat()
    finally:
        context.settings.deployment.heartbeat_file.unlink(missing_ok=True)
        await context.close()


def run(role: Role) -> None:
    coroutine: Coroutine[Any, Any, None] = run_fake_service(role)
    asyncio.run(coroutine)


__all__ = ["run", "run_fake_service"]
