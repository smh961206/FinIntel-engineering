from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from .budget_guard import AllowedOrigin, BudgetPolicy, SQLiteBudgetLedger


def _origins(values: list[str], *, allow_insecure_http_for_test: bool) -> tuple[AllowedOrigin, ...]:
    return tuple(
        AllowedOrigin.parse(
            value,
            allow_insecure_http_for_test=allow_insecure_http_for_test,
        )
        for value in values
    )


def _write(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def create_authorization(args: argparse.Namespace) -> int:
    total = args.total_request_limit
    policy = BudgetPolicy(
        authorization_id=args.authorization_id,
        approval_reference=args.approval_reference,
        allowed_origins=_origins(
            args.allowed_origin,
            allow_insecure_http_for_test=args.allow_insecure_http_for_test,
        ),
        login_origins=_origins(
            args.login_origin,
            allow_insecure_http_for_test=args.allow_insecure_http_for_test,
        ),
        business_origins=_origins(
            args.business_origin,
            allow_insecure_http_for_test=args.allow_insecure_http_for_test,
        ),
        valid_from=args.valid_from,
        valid_until=args.valid_until,
        total_request_limit=total,
        business_request_limit=args.business_request_limit
        if args.business_request_limit is not None
        else total,
        login_request_limit=args.login_request_limit
        if args.login_request_limit is not None
        else total,
        navigation_request_limit=(
            args.navigation_request_limit if args.navigation_request_limit is not None else total
        ),
        static_request_limit=args.static_request_limit
        if args.static_request_limit is not None
        else total,
        media_request_limit=args.media_request_limit
        if args.media_request_limit is not None
        else total,
        media_byte_limit=args.media_byte_limit,
        allowed_methods=tuple(args.allowed_method),
    )
    ledger = SQLiteBudgetLedger(args.db)
    ledger.create_authorization(policy, now=time.time())
    _write(
        {
            "status": "AUTHORIZED",
            "authorization_id": policy.authorization_id,
            "valid_from": policy.valid_from,
            "valid_until": policy.valid_until,
            "limits": {
                "total_requests": policy.total_request_limit,
                "business_requests": policy.business_request_limit,
                "login_requests": policy.login_request_limit,
                "navigation_requests": policy.navigation_request_limit,
                "static_requests": policy.static_request_limit,
                "media_requests": policy.media_request_limit,
                "media_bytes": policy.media_byte_limit,
            },
        }
    )
    return 0


def show(args: argparse.Namespace) -> int:
    _write(SQLiteBudgetLedger(args.db).snapshot(args.authorization_id))
    return 0


def revoke(args: argparse.Namespace) -> int:
    ledger = SQLiteBudgetLedger(args.db)
    ledger.revoke_authorization(args.authorization_id)
    _write({"status": "REVOKED", "authorization_id": args.authorization_id})
    return 0


def extend_media_scope(args: argparse.Namespace) -> int:
    origins = tuple(AllowedOrigin.parse(value) for value in args.media_origin)
    result = SQLiteBudgetLedger(args.db).extend_media_scope(
        args.authorization_id,
        origins,
        approval_reference=args.approval_reference,
        now=time.time(),
    )
    _write(result)
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="POC-03 persistent request budget ledger")
    subparsers = parser.add_subparsers(dest="command", required=True)

    create = subparsers.add_parser("create")
    create.add_argument("--db", required=True, type=Path)
    create.add_argument("--authorization-id", required=True)
    create.add_argument("--approval-reference", required=True)
    create.add_argument("--allowed-origin", action="append", required=True)
    create.add_argument("--login-origin", action="append", default=[])
    create.add_argument("--business-origin", action="append", default=[])
    create.add_argument("--allow-insecure-http-for-test", action="store_true")
    create.add_argument("--valid-from", required=True, type=float)
    create.add_argument("--valid-until", required=True, type=float)
    create.add_argument("--total-request-limit", required=True, type=int)
    create.add_argument("--business-request-limit", type=int)
    create.add_argument("--login-request-limit", type=int)
    create.add_argument("--navigation-request-limit", type=int)
    create.add_argument("--static-request-limit", type=int)
    create.add_argument("--media-request-limit", type=int)
    create.add_argument("--media-byte-limit", required=True, type=int)
    create.add_argument("--allowed-method", action="append", default=["GET", "HEAD"])
    create.set_defaults(handler=create_authorization)

    show_parser = subparsers.add_parser("show")
    show_parser.add_argument("--db", required=True, type=Path)
    show_parser.add_argument("--authorization-id", required=True)
    show_parser.set_defaults(handler=show)

    revoke_parser = subparsers.add_parser("revoke")
    revoke_parser.add_argument("--db", required=True, type=Path)
    revoke_parser.add_argument("--authorization-id", required=True)
    revoke_parser.set_defaults(handler=revoke)

    media_parser = subparsers.add_parser("extend-media-scope")
    media_parser.add_argument("--db", required=True, type=Path)
    media_parser.add_argument("--authorization-id", required=True)
    media_parser.add_argument("--approval-reference", required=True)
    media_parser.add_argument("--media-origin", action="append", required=True)
    media_parser.set_defaults(handler=extend_media_scope)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
