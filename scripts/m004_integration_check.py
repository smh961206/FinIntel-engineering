"""M0-03/M0-04 integration evidence through the real Nginx gateway."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import queue
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

TERMINAL_STATES = {"SUCCESS", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"}


@dataclass(frozen=True, slots=True)
class Session:
    client: httpx.Client
    csrf: str

    @property
    def cookie(self) -> str:
        value = self.client.cookies.get("finintel_session")
        if value is None:
            raise RuntimeError("session cookie missing")
        return value

    def close(self) -> None:
        self.client.close()


@dataclass(frozen=True, slots=True)
class SSEReader:
    connection: http.client.HTTPConnection
    response: http.client.HTTPResponse
    frames: queue.Queue[dict[str, Any]]
    thread: threading.Thread
    headers: dict[str, str]

    def next(self, *, timeout: float = 10) -> dict[str, Any]:
        return self.frames.get(timeout=timeout)

    def wait_event(self, *, timeout: float = 30) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            frame = self.next(timeout=max(0.1, deadline - time.monotonic()))
            if frame.get("closed"):
                raise RuntimeError("SSE stream closed before the expected event")
            if "event" in frame:
                return frame

    def close(self) -> None:
        self.connection.close()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _write_manifest(directory: Path) -> None:
    lines: list[str] = []
    for path in sorted(
        (
            item
            for item in directory.iterdir()
            if item.is_file() and item.name != "MANIFEST.sha256"
        ),
        key=lambda item: item.name,
    ):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(f"{digest}  ./{path.name}")
    (directory / "MANIFEST.sha256").write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8",
    )


def _session(base_url: str, origin: str) -> Session:
    client = httpx.Client(
        base_url=base_url,
        follow_redirects=False,
        timeout=15,
        trust_env=False,
    )
    response = client.get("/api/v1/session")
    response.raise_for_status()
    payload = response.json()
    if not payload["authenticated"]:
        client.close()
        raise RuntimeError("local session unexpectedly requires password")
    return Session(client=client, csrf=str(payload["csrf_token"]))


def _write_headers(
    session: Session, origin: str, key: str | None = None
) -> dict[str, str]:
    headers = {
        "Origin": origin,
        "X-CSRF-Token": session.csrf,
    }
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


def _wait_task(
    session: Session,
    task_id: str,
    *,
    states: set[str],
    timeout: float = 60,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = session.client.get(f"/api/v1/tasks/{task_id}")
        response.raise_for_status()
        last = response.json()
        if last["state"] in states:
            return last
        time.sleep(0.2)
    raise RuntimeError(f"task did not reach {sorted(states)}; last={last}")


def _create_fake_task(
    session: Session,
    origin: str,
    *,
    key: str,
    work_ms: int,
    steps: int = 1,
    mode: str = "success",
) -> dict[str, Any]:
    response = session.client.post(
        "/api/v1/fake/tasks",
        headers=_write_headers(session, origin, key),
        json={"work_ms": work_ms, "steps": steps, "mode": mode},
    )
    if response.status_code != 202:
        raise RuntimeError(
            f"fake task creation failed: {response.status_code} {response.text}"
        )
    return response.json()


def _sse_reader(
    base_url: str,
    cookie: str,
    *,
    epoch: str,
    after: int,
    last_event_id: str | None = None,
) -> SSEReader:
    parsed = urlsplit(base_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    connection = http.client.HTTPConnection(host, port, timeout=30)
    headers = {"Cookie": f"finintel_session={cookie}"}
    if last_event_id is not None:
        headers["Last-Event-ID"] = last_event_id
    connection.request(
        "GET",
        f"/api/v1/stream?epoch={epoch}&after={after}",
        headers=headers,
    )
    response = connection.getresponse()
    if response.status != 200:
        body = response.read().decode(errors="replace")
        connection.close()
        raise RuntimeError(f"SSE connect failed: {response.status} {body}")
    response_headers = {key.lower(): value for key, value in response.getheaders()}
    frames: queue.Queue[dict[str, Any]] = queue.Queue()

    def read_lines() -> None:
        frame: dict[str, Any] = {}
        try:
            while True:
                raw = response.readline()
                if raw == b"":
                    frames.put({"closed": True})
                    return
                line = raw.decode(errors="replace").rstrip("\r\n")
                if line.startswith(": "):
                    frames.put({"comment": line[2:]})
                elif line.startswith("retry:"):
                    frames.put({"retry": line.partition(":")[2].strip()})
                elif line.startswith("id:"):
                    frame["id"] = line.partition(":")[2].strip()
                elif line.startswith("event:"):
                    frame["event"] = line.partition(":")[2].strip()
                elif line.startswith("data:"):
                    frame["data"] = json.loads(line.partition(":")[2].strip())
                elif line == "" and "event" in frame:
                    frames.put(frame)
                    frame = {}
        except (AttributeError, OSError, ValueError) as error:
            frames.put({"closed": True, "error": f"{type(error).__name__}: {error}"})

    thread = threading.Thread(target=read_lines, daemon=True)
    thread.start()
    return SSEReader(
        connection=connection,
        response=response,
        frames=frames,
        thread=thread,
        headers=response_headers,
    )


class ComposeEnvironment:
    def __init__(
        self,
        *,
        repo_root: Path,
        project: str,
        docker_bin: str = "docker",
    ) -> None:
        self.repo_root = repo_root
        self.project = project
        self.docker_bin = docker_bin

    def run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                self.docker_bin,
                "compose",
                "--project-name",
                self.project,
                "--env-file",
                str(self.repo_root / ".env.example"),
                *args,
            ],
            cwd=self.repo_root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=180,
            check=check,
        )

    def psql(self, sql: str) -> str:
        result = self.run(
            "exec",
            "-T",
            "db",
            "psql",
            "-U",
            "postgres",
            "-d",
            "finintel",
            "-Atqc",
            sql,
        )
        return result.stdout.strip()

    def recover(self) -> str:
        return self.run("run", "-T", "--rm", "--no-deps", "recover").stdout

    def restart_worker_after_kill(self) -> None:
        self.run("up", "--detach", "--wait", "--wait-timeout", "180", "worker")


def _assert_rejections(
    session: Session,
    *,
    base_url: str,
    origin: str,
) -> dict[str, Any]:
    invalid_host = httpx.get(
        f"{base_url}/api/v1/session",
        headers={"Host": "evil.example"},
        trust_env=False,
        timeout=10,
    )
    assert invalid_host.status_code == 421, invalid_host.text

    cross_origin = session.client.post(
        "/api/v1/fake/tasks",
        headers={
            "Origin": "https://evil.example",
            "X-CSRF-Token": session.csrf,
            "Idempotency-Key": f"cross-{uuid.uuid4()}",
        },
        json={"work_ms": 100, "steps": 1, "mode": "success"},
    )
    assert cross_origin.status_code == 403, cross_origin.text

    missing_csrf = session.client.post(
        "/api/v1/fake/tasks",
        headers={
            "Origin": origin,
            "Idempotency-Key": f"missing-{uuid.uuid4()}",
        },
        json={"work_ms": 100, "steps": 1, "mode": "success"},
    )
    assert missing_csrf.status_code in {403, 422}, missing_csrf.text

    return {
        "invalid_host": invalid_host.status_code,
        "cross_origin": cross_origin.status_code,
        "missing_csrf": missing_csrf.status_code,
    }


def run_suite(
    *,
    base_url: str,
    origin: str,
    evidence_dir: Path,
    compose: ComposeEnvironment,
) -> None:
    session = _session(base_url, origin)
    try:
        health = session.client.get("/api/v1/health")
        assert health.status_code == 200
        health_payload = health.json()
        components = {
            item["name"]: item["status"] for item in health_payload["components"]
        }
        assert health_payload["status"] == "ok"
        assert components["business_runtime"] == "ready:fake"
        security = _assert_rejections(session, base_url=base_url, origin=origin)

        snapshot_response = session.client.get("/api/v1/snapshot")
        snapshot_response.raise_for_status()
        snapshot = snapshot_response.json()
        epoch = snapshot["epoch"]
        cursor = int(snapshot["cursor"])

        stream = _sse_reader(base_url, session.cookie, epoch=epoch, after=cursor)
        initial = stream.next(timeout=10)
        assert initial.get("retry") == "3000", initial
        assert stream.headers["content-type"] == "text/event-stream; charset=utf-8"
        assert stream.headers.get("cache-control") == "no-cache, no-transform"
        assert "content-encoding" not in stream.headers

        request_key = f"e2e-create-{uuid.uuid4()}"
        body = {"work_ms": 600, "steps": 6, "mode": "success"}
        create_headers = _write_headers(session, origin, request_key)
        created_at = time.monotonic()
        create = session.client.post(
            "/api/v1/fake/tasks",
            headers=create_headers,
            json=body,
        )
        assert create.status_code == 202, create.text
        created = create.json()
        task_id = created["task_id"]

        first_event = stream.wait_event(timeout=15)
        first_latency = time.monotonic() - created_at
        assert first_latency < 10, first_latency
        assert first_event["data"]["object_id"] == task_id
        first_event_id = first_event["id"]
        stream.close()

        final_task = _wait_task(session, task_id, states={"SUCCESS"}, timeout=30)
        assert final_task["progress"] == 1
        assert final_task["attempt_no"] >= 1
        attempts = session.client.get(f"/api/v1/tasks/{task_id}/attempts")
        attempts.raise_for_status()
        assert attempts.json()["items"]

        replay = _sse_reader(
            base_url,
            session.cookie,
            epoch=epoch,
            after=0,
            last_event_id=first_event_id,
        )
        replay_events: list[dict[str, Any]] = []
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            event = replay.wait_event(timeout=10)
            replay_events.append(event)
            if (
                event["data"].get("topic") == "task.completed"
                and event["data"]["payload"]["task_id"] == task_id
            ):
                break
        replay.close()
        assert replay_events[0]["id"] != first_event_id
        assert int(replay_events[0]["id"]) > int(first_event_id)
        assert any(
            event["data"]["topic"] == "task.completed" for event in replay_events
        )
        persistence = {
            "outbox_published": compose.psql(
                "SELECT published_at IS NOT NULL "
                f"FROM finintel.outbox WHERE dedup_key='{task_id}:1'"
            )
            == "t",
            "domain_event_count": int(
                compose.psql(
                    "SELECT count(*) FROM finintel.domain_events "
                    f"WHERE object_id='{task_id}'"
                )
            ),
            "procrastinate_succeeded_jobs": int(
                compose.psql(
                    "SELECT count(*) FROM procrastinate.procrastinate_jobs "
                    f"WHERE queueing_lock='task:{task_id}:1' AND status='succeeded'"
                )
            ),
        }
        assert persistence["outbox_published"]
        assert persistence["domain_event_count"] >= 2
        assert persistence["procrastinate_succeeded_jobs"] == 1

        duplicate = session.client.post(
            "/api/v1/fake/tasks",
            headers=create_headers,
            json=body,
        )
        assert duplicate.status_code == 202
        assert duplicate.json()["task_id"] == task_id
        conflict = session.client.post(
            "/api/v1/fake/tasks",
            headers=create_headers,
            json={**body, "work_ms": 601},
        )
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
        pause_task = _create_fake_task(
            session,
            origin,
            key=f"pause-{uuid.uuid4()}",
            work_ms=12_000,
            steps=10,
        )["task_id"]
        _wait_task(session, pause_task, states={"RUNNING"}, timeout=20)
        pause = session.client.post(
            f"/api/v1/fake/tasks/{pause_task}/pause",
            headers=_write_headers(session, origin, f"pause-{uuid.uuid4()}"),
        )
        assert pause.status_code == 200, pause.text
        paused = _wait_task(
            session, pause_task, states={"WAITING_DEPENDENCY"}, timeout=20
        )
        assert paused["control"] == "paused"
        resume = session.client.post(
            f"/api/v1/fake/tasks/{pause_task}/resume",
            headers=_write_headers(session, origin, f"resume-{uuid.uuid4()}"),
        )
        assert resume.status_code == 200, resume.text
        _wait_task(session, pause_task, states={"SUCCESS"}, timeout=30)

        cancel_task = _create_fake_task(
            session,
            origin,
            key=f"cancel-{uuid.uuid4()}",
            work_ms=12_000,
            steps=10,
        )["task_id"]
        _wait_task(session, cancel_task, states={"RUNNING"}, timeout=20)
        cancel = session.client.post(
            f"/api/v1/tasks/{cancel_task}/cancel",
            headers=_write_headers(session, origin, f"cancel-{uuid.uuid4()}"),
        )
        assert cancel.status_code == 200, cancel.text
        cancelled = _wait_task(session, cancel_task, states={"CANCELLED"}, timeout=20)
        assert cancelled["state"] == "CANCELLED"

        rerun = session.client.post(
            f"/api/v1/tasks/{task_id}/rerun",
            headers=_write_headers(session, origin, f"rerun-{uuid.uuid4()}"),
            json={
                "stage": "runtime.fake",
                "use_latest_config": False,
                "reason": "M0-04 integration rerun",
            },
        )
        assert rerun.status_code == 202, rerun.text
        rerun_id = rerun.json()["task_id"]
        assert rerun_id != task_id
        _wait_task(session, rerun_id, states={"SUCCESS"}, timeout=30)

        kill_task = _create_fake_task(
            session,
            origin,
            key=f"kill-{uuid.uuid4()}",
            work_ms=60_000,
            steps=60,
        )["task_id"]
        _wait_task(session, kill_task, states={"RUNNING"}, timeout=20)
        compose.run("kill", "worker")
        compose.psql(
            "UPDATE finintel.task_attempts "
            "SET lease_expires_at=clock_timestamp()-interval '1 second' "
            f"WHERE task_id='{kill_task}' AND state='RUNNING'"
        )
        compose.psql(
            "UPDATE finintel.tasks "
            "SET input_manifest=jsonb_set(input_manifest, '{fake_work_ms}', '150') "
            f"WHERE id='{kill_task}'"
        )
        recovery_output = compose.recover()
        compose.restart_worker_after_kill()
        recovered = _wait_task(session, kill_task, states={"SUCCESS"}, timeout=40)
        assert recovered["attempt_no"] >= 2
        recovery_attempts = session.client.get(f"/api/v1/tasks/{kill_task}/attempts")
        recovery_attempts.raise_for_status()
        attempt_states = [item["state"] for item in recovery_attempts.json()["items"]]
        assert "LOST" in attempt_states

        logout_session = _session(base_url, origin)
        logout_snapshot = logout_session.client.get("/api/v1/snapshot").json()
        logout_stream = _sse_reader(
            base_url,
            logout_session.cookie,
            epoch=logout_snapshot["epoch"],
            after=int(logout_snapshot["cursor"]),
        )
        assert logout_stream.next(timeout=10).get("retry") == "3000"
        logout = logout_session.client.post(
            "/api/v1/session/logout",
            headers=_write_headers(logout_session, origin, f"logout-{uuid.uuid4()}"),
        )
        assert logout.status_code == 200, logout.text
        closed_after_logout = False
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            frame = logout_stream.next(timeout=max(0.1, deadline - time.monotonic()))
            if frame.get("closed"):
                closed_after_logout = True
                break
        logout_stream.close()
        logout_session.close()
        assert closed_after_logout

        expiry_session = _session(base_url, origin)
        expiry_snapshot = expiry_session.client.get("/api/v1/snapshot").json()
        expiry_stream = _sse_reader(
            base_url,
            expiry_session.cookie,
            epoch=expiry_snapshot["epoch"],
            after=int(expiry_snapshot["cursor"]),
        )
        assert expiry_stream.next(timeout=10).get("retry") == "3000"
        compose.psql(
            "UPDATE finintel.local_sessions "
            "SET idle_expires_at=clock_timestamp()-interval '1 second' "
            "WHERE revoked_at IS NULL"
        )
        closed_after_expiry = False
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            frame = expiry_stream.next(timeout=max(0.1, deadline - time.monotonic()))
            if frame.get("closed"):
                closed_after_expiry = True
                break
        expiry_stream.close()
        expiry_session.close()
        assert closed_after_expiry

        reset_session = _session(base_url, origin)
        reset_snapshot = reset_session.client.get("/api/v1/snapshot").json()
        old_epoch = reset_snapshot["epoch"]
        high = int(
            compose.psql("SELECT last_id FROM finintel.event_cursor WHERE singleton")
        )
        compose.psql(f"DELETE FROM finintel.domain_events WHERE event_id <= {high}")
        expired_stream = _sse_reader(
            base_url,
            reset_session.cookie,
            epoch=old_epoch,
            after=0,
        )
        expired = expired_stream.wait_event(timeout=10)
        expired_stream.close()
        assert expired["event"] == "stream.reset"
        assert expired["data"]["reason"] == "cursor_expired"

        compose.psql(
            "UPDATE finintel.event_cursor SET epoch=gen_random_uuid() WHERE singleton"
        )
        epoch_stream = _sse_reader(
            base_url,
            reset_session.cookie,
            epoch=old_epoch,
            after=high,
        )
        epoch_reset = epoch_stream.wait_event(timeout=10)
        epoch_stream.close()
        assert epoch_reset["event"] == "stream.reset"
        assert epoch_reset["data"]["reason"] == "epoch_changed"
        reset_session.close()

        refreshed_recovery = compose.recover()
        _write_json(
            evidence_dir / "compose-e2e.json",
            {
                "status": "passed",
                "generated_at": datetime.now(UTC).isoformat(),
                "health": health_payload,
                "security": security,
                "task_id": task_id,
                "task_final_state": final_task["state"],
                "attempts": attempts.json()["items"],
                "persistence": persistence,
                "sse": {
                    "content_type": stream.headers["content-type"],
                    "cache_control": stream.headers.get("cache-control"),
                    "x_accel_buffering": stream.headers.get("x-accel-buffering"),
                    "content_encoding": stream.headers.get(
                        "content-encoding", "absent"
                    ),
                    "first_event_id": first_event_id,
                    "first_event_latency_seconds": round(first_latency, 3),
                    "last_event_id_replay_ids": [
                        event["id"] for event in replay_events
                    ],
                    "heartbeat": "observed in M0-04 independent suite",
                    "cursor_expired_reset": expired["data"],
                    "epoch_changed_reset": epoch_reset["data"],
                },
                "idempotency": {
                    "same_request_same_task": True,
                    "different_body_conflict": conflict.json()["code"],
                },
                "pause_resume": {
                    "paused_state": paused["state"],
                    "paused_control": paused["control"],
                    "resumed_task_id": pause_task,
                },
                "cancel": {
                    "task_id": cancel_task,
                    "final_state": cancelled["state"],
                },
                "rerun": {
                    "parent_task_id": task_id,
                    "child_task_id": rerun_id,
                },
                "worker_failure": {
                    "task_id": kill_task,
                    "attempt_states": attempt_states,
                    "recovery_output": recovery_output.strip().splitlines()[-1],
                    "final_attempt_no": recovered["attempt_no"],
                },
                "session_invalidation": {
                    "logout_closed_sse": closed_after_logout,
                    "natural_expiry_closed_sse": closed_after_expiry,
                },
                "recovery_marker_refreshed": refreshed_recovery.strip().splitlines()[
                    -1
                ],
                "real_platform_calls": False,
                "real_ai_calls": False,
                "real_financial_calls": False,
            },
        )
        _write_manifest(evidence_dir)
        print(
            json.dumps(
                {"status": "passed", "evidence": str(evidence_dir)}, sort_keys=True
            )
        )
    finally:
        session.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--project", required=True)
    parser.add_argument("--evidence-dir", required=True, type=Path)
    parser.add_argument("--docker-bin", default="docker")
    args = parser.parse_args()
    run_suite(
        base_url=args.base_url,
        origin=args.origin,
        evidence_dir=args.evidence_dir,
        compose=ComposeEnvironment(
            repo_root=args.repo_root,
            project=args.project,
            docker_bin=args.docker_bin,
        ),
    )


if __name__ == "__main__":
    main()
