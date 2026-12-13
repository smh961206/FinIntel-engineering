from __future__ import annotations

import argparse
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .budget_guard import (
    AllowedOrigin,
    BudgetDenied,
    BudgetedHttpClient,
    BudgetPolicy,
    RequestBudgetGuard,
    RequestCategory,
    SQLiteBudgetLedger,
)

AUTHORIZATION_ID = "container-restart-fixture"


class _Counter:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.value = int(path.read_text(encoding="utf-8")) if path.exists() else 0

    def increment(self) -> None:
        with self.lock:
            self.value += 1
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(f"{self.value}\n", encoding="utf-8")
            os.replace(temporary, self.path)


class _Server(ThreadingHTTPServer):
    counter: _Counter


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self) -> None:
        server = self.server
        if not isinstance(server, _Server):
            self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        server.counter.increment()
        body = b"ok"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


def _policy(origin: str) -> BudgetPolicy:
    allowed = AllowedOrigin.parse(origin, allow_insecure_http_for_test=True)
    return BudgetPolicy(
        authorization_id=AUTHORIZATION_ID,
        approval_reference="POC-03 Stage B1 offline container fixture",
        allowed_origins=(allowed,),
        login_origins=(),
        business_origins=(allowed,),
        valid_from=0,
        valid_until=4_102_444_800,
        total_request_limit=300,
        business_request_limit=300,
        login_request_limit=300,
        navigation_request_limit=300,
        static_request_limit=300,
        media_request_limit=0,
        media_byte_limit=0,
    )


def _write(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def run_server(args: argparse.Namespace) -> int:
    args.state_dir.mkdir(parents=True, exist_ok=True)
    server = _Server(("0.0.0.0", args.port), _Handler)
    server.counter = _Counter(args.state_dir / "server-hits.txt")
    (args.state_dir / "server-ready").write_text("ready\n", encoding="utf-8")
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


def run_seed(args: argparse.Namespace) -> int:
    ledger = SQLiteBudgetLedger(args.db)
    ledger.create_authorization(_policy(args.origin), now=100)
    guard = RequestBudgetGuard(ledger, AUTHORIZATION_ID, clock=lambda: 100)
    client = BudgetedHttpClient(guard, timeout_s=10)
    for _ in range(299):
        response = client.get(
            f"{args.origin}/probe",
            category=RequestCategory.BUSINESS_API,
        )
        if response.status != 200:
            raise RuntimeError("seed request failed")
    _write(
        args.state_dir / "seed-result.json",
        {
            "phase": "seed",
            "successful_requests": 299,
            "budget": guard.evidence(),
        },
    )
    return 0


def run_final(args: argparse.Namespace) -> int:
    ledger = SQLiteBudgetLedger(args.db)
    guard = RequestBudgetGuard(ledger, AUTHORIZATION_ID, clock=lambda: 100)
    guard.ensure_active()

    def request(_: int) -> tuple[bool, str]:
        try:
            response = BudgetedHttpClient(guard, timeout_s=10).get(
                f"{args.origin}/probe",
                category=RequestCategory.BUSINESS_API,
            )
            return response.status == 200, "allowed"
        except BudgetDenied as exc:
            return False, exc.reason.value

    with ThreadPoolExecutor(max_workers=16) as executor:
        outcomes = list(executor.map(request, range(16)))
    allowed = sum(1 for success, _ in outcomes if success)
    denied = sum(1 for success, _ in outcomes if not success)
    server_hits = int((args.state_dir / "server-hits.txt").read_text(encoding="utf-8"))
    payload = {
        "phase": "final_after_container_restart",
        "allowed": allowed,
        "denied": denied,
        "denial_reasons": sorted({reason for success, reason in outcomes if not success}),
        "server_hits": server_hits,
        "budget": guard.evidence(),
    }
    _write(args.state_dir / "final-result.json", payload)
    if (allowed, denied, server_hits) != (1, 15, 300):
        return 1
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="POC-03 budget container restart gate")
    subparsers = parser.add_subparsers(dest="role", required=True)

    server = subparsers.add_parser("server")
    server.add_argument("--state-dir", required=True, type=Path)
    server.add_argument("--port", required=True, type=int)
    server.set_defaults(handler=run_server)

    seed = subparsers.add_parser("seed")
    seed.add_argument("--state-dir", required=True, type=Path)
    seed.add_argument("--db", required=True, type=Path)
    seed.add_argument("--origin", required=True)
    seed.set_defaults(handler=run_seed)

    final = subparsers.add_parser("final")
    final.add_argument("--state-dir", required=True, type=Path)
    final.add_argument("--db", required=True, type=Path)
    final.add_argument("--origin", required=True)
    final.set_defaults(handler=run_final)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
