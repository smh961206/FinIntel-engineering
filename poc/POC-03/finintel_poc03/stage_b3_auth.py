from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .models import Platform
from .platform_session import (
    LoginRun,
    SessionResult,
    authorize_with_qr,
    ensure_authorized_session,
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def validate_session(run: LoginRun) -> dict[str, Any]:
    from .stage_b2 import _auth_preflight

    return _auth_preflight(
        platform=run.platform,
        target_url=run.target_url,
        state_dir=run.state_dir,
        key_file=run.key_file,
        credential_id=run.credential_id,
    )


def _login_result(
    run: LoginRun,
    session: SessionResult,
    *,
    qr_path: Path,
) -> dict[str, Any]:
    return {
        "status": "AUTHORIZED",
        "platform": run.platform.value,
        "completed_at": _now(),
        "approval_reference": run.approval_reference,
        "target_url": run.target_url,
        "identity": {
            "platform_creator_id": session.auth.get("platform_creator_id"),
            "identity_label": session.auth.get("identity_label"),
            "auth_verified_by": session.auth.get("auth_verified_by"),
        },
        "auth_source": session.source.value,
        "state_reused": session.state_reused,
        "qr_scan_used": session.qr_scan_used,
        "initial_state_status": session.initial_state_status.value,
        "state_path_recorded": False,
        "cookie_count": len(session.storage_state.get("cookies", [])),
        "storage_state_encrypted": True,
        "credential_values_logged": False,
        "qr_deleted": not qr_path.exists(),
    }


def login(run: LoginRun) -> Path:
    run.output_dir.mkdir(parents=True, exist_ok=True)
    status_path = run.output_dir / f"{run.platform.value}-login-status.json"
    result_path = run.output_dir / f"{run.platform.value}-login-result.json"
    qr_path = run.output_dir / f"{run.platform.value}-qr.png"
    _write_json(
        status_path,
        {
            "status": "CHECKING_SAVED_SESSION",
            "platform": run.platform.value,
            "observed_at": _now(),
            "approval_reference": run.approval_reference,
        },
    )
    try:
        session = ensure_authorized_session(
            run,
            validate=lambda: validate_session(run),
            authorize_with_qr=lambda: authorize_with_qr(run),
        )
    except Exception as exc:
        _write_json(
            status_path,
            {
                "status": "LOGIN_FAILED",
                "platform": run.platform.value,
                "observed_at": _now(),
                "error_type": type(exc).__name__,
                "credential_values_logged": False,
            },
        )
        raise

    if qr_path.exists():
        qr_path.unlink()
    result = _login_result(run, session, qr_path=qr_path)
    _write_json(result_path, result)
    _write_json(
        status_path,
        {
            "status": "AUTHORIZED",
            "platform": run.platform.value,
            "observed_at": _now(),
            "auth_source": session.source.value,
            "state_reused": session.state_reused,
            "qr_scan_used": session.qr_scan_used,
            "qr_deleted": not qr_path.exists(),
        },
    )
    return result_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="POC-03 reusable QR authorization")
    parser.add_argument("--platform", required=True, choices=[item.value for item in Platform])
    parser.add_argument("--target-url", required=True)
    parser.add_argument("--credential-id", required=True)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--key-file", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--approval-reference", required=True)
    parser.add_argument("--timeout-s", type=int, default=900)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    path = login(
        LoginRun(
            platform=Platform(args.platform),
            target_url=args.target_url,
            credential_id=args.credential_id,
            state_dir=args.state_dir,
            key_file=args.key_file,
            output_dir=args.output_dir,
            approval_reference=args.approval_reference,
            timeout_s=args.timeout_s,
        )
    )
    result = json.loads(path.read_text(encoding="utf-8"))
    print(
        f"PASS: {result['auth_source']} platform session; "
        f"reused={str(result['state_reused']).lower()}; evidence={path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
