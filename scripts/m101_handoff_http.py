"""仅供单次本机回环联调的合成授权应用，不注册到正式服务。"""

import asyncio
import base64
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from m101_handoff_wire import Command, Read, Reply, Send, Start, call
from m101_web_handoff import Trial
from playwright.async_api import Error, Page
from pydantic import ValidationError
from starlette.middleware.base import RequestResponseEndpoint

from finintel.auth.handoff import HandoffLease, Pointer, Rejected, digest

ROOT = "/api/v1/auth-sessions"


class HTTPTrial(Trial):
    lease: HandoffLease | None = None
    frame: bytes | None = None
    last_poll = 0.0
    expires_at: datetime | None = None

    def __init__(self, source: Page, panel: Page | None, clean: Page):
        super().__init__(source, panel, clean)
        self.stopped = asyncio.Event()

    async def display(self, mode: str, png: bytes | None = None) -> None:
        self.frame = png if mode == "manual" else None

    def stop(self, *_: object) -> None:
        self.frame = None
        if self.lease:
            self.lease.revoke()
        super().stop()
        self.stopped.set()

    async def close(self) -> None:
        self.stop()
        if not self.source.is_closed():
            await self.source.context.close()

    async def watch(self) -> None:
        try:
            while not self.ended:
                if self.lease:
                    self.check()
                    if time.monotonic() - self.last_poll > 2:
                        break
                await asyncio.sleep(0.1)
        except RuntimeError:
            pass
        finally:
            await self.close()


def application(
    trial: HTTPTrial | Path,
    origin: str,
    cookie: str,
    csrf: str,
    client: str,
    *,
    react: bool = False,
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    owner = uuid4()
    if isinstance(trial, HTTPTrial):
        trial.panel_url = origin + "/"

    async def execute(cmd: Command) -> Reply:
        if isinstance(trial, Path):
            return await call(trial, cmd)
        return await dispatch(trial, cmd)

    def proof(request: Request) -> str:
        token = request.headers.get("x-handoff-lease", "")
        if not re.fullmatch("[0-9a-f]{64}", token):
            raise Rejected(403)
        return digest(token).hex()

    @app.middleware("http")
    async def boundary(request: Request, call_next: RequestResponseEndpoint) -> Response:
        try:
            headers = request.headers
            if (
                headers.get("host") != origin.removeprefix("http://")
                or not secrets.compare_digest(
                    request.cookies.get("finintel_session", "").encode(), cookie.encode()
                )
                or headers.get("sec-fetch-site", "same-origin") not in {"same-origin", "none"}
                or request.url.query
            ):
                raise Rejected(403)
            if request.method == "POST":
                if (
                    headers.get("origin") != origin
                    or not secrets.compare_digest(
                        headers.get("x-csrf-token", "").encode(), csrf.encode()
                    )
                    or not 1 <= len(headers.get("idempotency-key", "")) <= 128
                ):
                    raise Rejected(403)
                if (
                    headers.get("content-type") != "application/json"
                    or not re.fullmatch(r"[0-9]{1,4}", headers.get("content-length", ""))
                    or int(headers["content-length"]) > 1024
                ):
                    raise Rejected(400)
            result = await call_next(request)
        except Rejected as exc:
            result = JSONResponse(
                {
                    "type": "about:blank",
                    "title": "接管请求已拒绝",
                    "status": exc.status,
                    "code": "HANDOFF_REJECTED",
                    "request_id": str(uuid4()),
                    "retryable": False,
                },
                status_code=exc.status,
                media_type="application/problem+json",
            )
        result.headers.update(
            {
                "Cache-Control": "no-store",
                "Cross-Origin-Resource-Policy": "same-origin",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
            }
        )
        return result

    @app.get("/")
    async def panel() -> Response:
        html = Path(__file__).with_name("m101_web_handoff.html").read_text()
        html = html.replace("img-src data:", "connect-src 'self'; img-src data: blob:")
        html = html.replace("<title>", f'<meta name="csrf" content="{csrf}"><title>')
        html = html.replace('again.hidden = mode !== "qr";', "again.hidden = true;")
        if react:
            html = html.split("<style>", 1)[0] + '<body><div id="root"></div></body></html>'
        html = html.replace("</html>", f'<script type="module">{client}</script></html>')
        return HTMLResponse(html)

    @app.post(ROOT)
    async def start(request: Request) -> Response:
        try:
            body = await request.json()
        except ValueError:
            raise Rejected(400) from None
        if body != {"platform": "douyin"}:
            raise Rejected(400)
        reply = await execute(Start(action="start", owner=owner, proof=proof(request)))
        if not reply.scan or not reply.expires:
            raise Rejected(503)
        return JSONResponse(
            {
                "platform": "douyin",
                "id": str(reply.scan),
                "state": "pending",
                "expires_at": reply.expires.isoformat(),
                "qr_url": None,
            }
        )

    @app.get(ROOT + "/{session_id}/handoff")
    async def read(request: Request, session_id: UUID) -> Response:
        result = await execute(
            Read(action="read", owner=owner, proof=proof(request), scan=session_id)
        )
        if result.status == 204 and result.phase:
            return Response(status_code=204, headers={"X-Handoff-Phase": result.phase})
        if not result.png or not result.generation or not result.sequence or not result.expires:
            raise Rejected(503)
        return JSONResponse(
            {
                "png": result.png,
                "generation": result.generation,
                "sequence": result.sequence,
                "expires_at": result.expires.isoformat(),
            }
        )

    @app.post(ROOT + "/{session_id}/handoff")
    async def send(request: Request, session_id: UUID) -> Response:
        try:
            event = Pointer.model_validate_json(await request.body())
        except ValidationError:
            raise Rejected(422) from None
        reply = await execute(
            Send(
                action="input",
                owner=owner,
                proof=proof(request),
                scan=session_id,
                event=event,
                key=digest(request.headers["idempotency-key"]).hex(),
            )
        )
        if reply.status != 204:
            raise Rejected(503)
        return Response(status_code=204)

    @app.get(ROOT + "/{session_id}/qr")
    async def qr(request: Request, session_id: UUID) -> Response:
        result = await execute(
            Read(action="qr", owner=owner, proof=proof(request), scan=session_id)
        )
        if not result.png or result.generation:
            raise Rejected(503)
        return Response(base64.b64decode(result.png, validate=True), media_type="image/png")

    @app.post(ROOT + "/{session_id}/cancel")
    async def cancel(request: Request, session_id: UUID) -> Response:
        await execute(Read(action="cancel", owner=owner, proof=proof(request), scan=session_id))
        return JSONResponse({"ok": True})

    return app


async def dispatch(trial: HTTPTrial, cmd: Command) -> Reply:
    if isinstance(cmd, Start):
        if trial.lease or trial.ended:
            raise Rejected(409)
        trial.lease = HandoffLease(cmd.owner, uuid4(), cmd.proof, trial.deadline)
        trial.last_poll = time.monotonic()
        expires = datetime.now(UTC) + timedelta(seconds=trial.deadline - time.monotonic())
        trial.expires_at = expires
        try:
            await trial.begin()
            trial.lease.check()
        except (RuntimeError, Error):
            trial.stop()
            raise Rejected(410) from None
        return Reply(status=200, scan=trial.lease.scan, expires=expires)
    lease = trial.lease
    if not lease:
        raise Rejected(410)
    lease.authorize(cmd.owner, cmd.scan, cmd.proof)
    if time.monotonic() - trial.last_poll >= 2:
        trial.stop()
        raise Rejected(410)
    try:
        trial.check()
    except RuntimeError:
        raise Rejected(410) from None
    trial.last_poll = time.monotonic()
    if isinstance(cmd, Send):
        try:
            lease.claim(cmd.key)
            await trial.accept(cmd.event.model_dump())
            lease.finish()
        except Rejected:
            trial.stop()
            raise
        except (RuntimeError, Error):
            trial.stop()
            raise Rejected(409) from None
        except asyncio.CancelledError:
            trial.stop()
            raise
        return Reply(status=204)
    if cmd.action == "cancel":
        await trial.close()
        return Reply(status=200)
    if cmd.action == "qr":
        if trial.frame or trial.busy or not trial.png:
            raise Rejected(404)
        return Reply(status=200, png=base64.b64encode(trial.png).decode())
    if not trial.frame or not trial.generation or trial.busy:
        return Reply(status=204, phase="qr" if trial.png and not trial.busy else "waiting")
    if trial.expires_at is None:
        raise Rejected(410)
    return Reply(
        status=200,
        png=base64.b64encode(trial.frame).decode(),
        generation=trial.generation,
        sequence=trial.next_event,
        expires=min(trial.expires_at, datetime.now(UTC) + timedelta(seconds=2)),
    )
