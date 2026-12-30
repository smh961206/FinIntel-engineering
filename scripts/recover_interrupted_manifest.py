"""只为经授权的一次关场补齐缺失的两份清单。默认预览，禁止本工具直接投递。"""

import argparse
import asyncio
import hashlib
import itertools
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from uuid import UUID

from finintel.collection.live_sessions import notify_session
from finintel.db.models import AuditLog, Creator, MediaSegment, RecordingRun, Task
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.access import media_directory
from finintel.recording.backfill import _snapshot
from finintel.recording.cleanup_preview import _verification_blocks
from finintel.recording.dispatch import _batches, _manifest
from finintel.recording.equivalence import _materialize, _tracks
from finintel.recording.flv_retry import idle_probe, require_idle
from finintel.recording.input_journal import InputEvidence, part_name, verify_input
from finintel.recording.lease import Ticket
from finintel.recording.media_discontinuity import scan_media_gaps
from finintel.recording.native_replay import (
    _check_segments,
    _extract,
    _normalize,
    _restore,
    _segment,
)
from finintel.recording.playback import _status, _videos
from finintel.recording.reclaim_status import recording_protected
from finintel.recording.replicas import _fingerprint
from finintel.recording.rolling import (
    RollingIndex,
    publish_manifest,
    sealed_digest,
    spool_gaps,
    spool_inventory,
)
from finintel.recording.session import Session
from finintel.recording.supervisor import _prepare_manifest, claim_recorded_runs
from finintel.recording.tail import _final, verify_tail
from sqlalchemy import func, select, text

SCOPE = "85823e04cd1196f605cedb20389fb2d82beda0a0b80ee3f533963aa5d2990b7e"


def require(ok, label):
    if not ok:
        raise ValueError(label)


def digest(data):
    return hashlib.sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()


def eligible(run):
    p = run.process_info
    require(hashlib.sha256(str(run.session_id).encode()).hexdigest() == SCOPE, "scope")
    require(run.run_no == 1 and run.state == "INTERRUPTED" and run.ended_at, "run")
    require(
        p.get("stop_error_stage") == "CAPTURE"
        and p.get("stop_error_errno") == 1
        and p.get("stop_error_type") == "PermissionError",
        "failure",
    )
    require(
        p.get("continuous") is True
        and p.get("synthetic") is False
        and p.get("start_ms") == 0
        and p.get("tail_unverified") is True
        and p.get("media_validation_state") == "PARTIAL"
        and p.get("independent_video_recovery")
        and not p.get("manual_stop")
        and not p.get("gaps")
        and not p.get("media_gaps"),
        "tail",
    )
    require(
        not any(
            k in p
            for k in (
                "manifest",
                "manifest_sha256",
                "audio_batches",
                "last_end_ms",
                "input_capture",
                "pending_final_sha256",
                "deferred_archive",
                "audio_dispatch_complete",
                "raw_recovery",
                "video_backfill",
                "audio_review_v1",
                "manifest_recovery",
            )
        ),
        "existing",
    )
    require(len(p["hls_tail"]) == 4, "prefix")


def check_boundaries(records):
    # 清单按每五片计数。正式调度在窗口内部遇到断点时另拆批，不能把两者混用。
    require(len(records) == 59 and records[-1][1] == 349561, "extent")
    boundaries = [
        (i, a[1], b[0])
        for i, (a, b) in enumerate(itertools.pairwise(records), 1)
        if a[1] != b[0]
    ]
    require(boundaries == [(41, 246000, 246004)], "boundary")
    batches = _batches(records)
    require(len(batches) == 13 and batches[8:10] == [(40, 41), (41, 45)], "batches")


def prepare(root, live, run, check):
    eligible(run)
    p = run.process_info
    folder = root / run.id.hex
    check()
    for pattern, amount in (("spool-*.ts", 59), ("video-*.mkv", 6), ("*.csv", 2)):
        paths = list(folder.glob(pattern))
        require(
            len(paths) == amount
            and all(not p.is_symlink() and p.is_file() for p in paths),
            "files",
        )
    sizes = []
    sha = hashlib.sha256()
    for i in range(2):
        path = folder / part_name(i)
        require(not path.is_symlink() and path.is_file(), "part")
        sizes.append(path.stat().st_size)
        with path.open("rb") as f:
            for block in iter(lambda: f.read(2**20), b""):
                sha.update(block)
    cp = p["input_checkpoint"]
    require(
        cp["size"] == sum(sizes)
        and cp["sha256"] == sha.hexdigest()
        and cp.get("format", "flv") == "flv"
        and sizes[0] == 256 * 1024**2
        and 0 < sizes[1] < sizes[0]
        and len(list(folder.glob("capture-input-*.part"))) == 1,
        "input",
    )
    marker = {
        "run": str(run.id),
        "session": str(run.session_id),
        "fence": run.fence,
        "name": part_name(0),
        "size": sum(sizes),
        "sha256": sha.hexdigest(),
        "parts": sizes,
    }
    proof = InputEvidence(
        sum(sizes), sha.hexdigest(), digest(marker), parts=tuple(sizes)
    )
    check()
    old = verify_tail(root, run, check_idle=check)
    require(len(old.videos) == 6 and not old.gaps and not old.final, "videos")
    ticket = Ticket(live.creator_id, live.id, run.id, run.run_no, run.fence, True)
    session = Session(live.id, run.started_at, run_no=run.run_no, recorder="STARTING")
    index = RollingIndex(folder, ticket, 0)
    index.pending = [tuple(row) for row in p["hls_tail"]]
    index.closed_videos = list(old.videos)
    check()
    result, videos, m = _prepare_manifest(
        folder, ticket, session, 0, index, continuous=True
    )
    require(
        videos == old.videos and videos[-1].end_ms == p["recovered_video_end_ms"],
        "extent",
    )
    require(
        len(result.spools) == 59
        and not result.gaps
        and not m.get("spool_validation")
        and m["spool_gaps"] == [[246000, 246004]]
        and not m.get("audio_joins")
        and m.get("media_gap_validation") == "VERIFIED"
        and m.get("media_gaps") == [],
        "coverage",
    )
    pieces = m["segments"][len(videos) :]
    require(spool_gaps(pieces, 0) == m["spool_gaps"], "gaps")
    check_boundaries(
        [
            (start, end, size, sha)
            for (_, start, end, size), sha in zip(
                pieces, m["spool_sha256"], strict=True
            )
        ]
    )
    m["input_capture"] = proof.metadata()
    check()
    return marker, m, videos


def publish(folder, name, data):
    target = folder / name
    require(not target.is_symlink(), "symlink")
    if target.exists():
        require(sealed_digest(target) == digest(data), "conflict")
    else:
        require(publish_manifest(target, data) == digest(data), "publish")


def confirmed(run, m):
    info = dict(run.process_info)
    prior = {
        k: info.pop(k)
        for k in (
            "independent_video_recovery",
            "recovered_video_end_ms",
            "recovered_videos",
            "stop_error_stage",
            "stop_error_type",
            "stop_error_errno",
            "tail_unverified",
            "hls_tail",
            "sealed_videos",
            "media_validation_state",
        )
        if k in info
    }
    end = m["videos"][-1]["end_ms"]
    info.update(
        manifest_recovery={"previous_state": run.state, "previous": prior},
        manifest="manifest.json",
        manifest_sha256=digest(m),
        input_capture=m["input_capture"],
        last_end_ms=end,
        recorded_media_ms=end,
        media_validation_state=None,
        media_gap_validation=m["media_gap_validation"],
        media_gaps=m["media_gaps"],
        audio_joins=m.get("audio_joins", []),
        audio_batches=(len(m["spool_sha256"]) + 4) // 5,
        tail_unverified=False,
        **spool_inventory(m),
    )
    return info


async def snapshot(db, sid, rid, lock=False):
    await db.execute(text("SET LOCAL lock_timeout='300ms'"))
    require(not await recording_protected(db), "protected")
    live, runs = await _snapshot(db, sid, {rid}, lock=lock)
    require(len(runs) == 1 and runs[0].id == rid, "generation")
    run = runs[0]
    eligible(run)
    for stmt in (
        select(Task.id).where(Task.content_id == live.content_id),
        select(MediaSegment.id).where(
            MediaSegment.run_id == rid, MediaSegment.track == "audio"
        ),
    ):
        require(await db.scalar(stmt.limit(1)) is None, "task")
    return live, run


async def registered(db, sid, rid, videos):
    rows = (await db.execute(_videos(sid).order_by(MediaSegment.sequence_no))).all()
    now = await db.scalar(select(func.clock_timestamp()))
    require(len(rows) == len(videos), "count")
    for i, ((seg, art, blob, owner, content), v) in enumerate(
        zip(rows, videos, strict=True)
    ):
        require(
            _status(seg, art, blob, owner, content, now) == 200
            and owner.id == rid
            and seg.sequence_no == i
            and (
                seg.start_ms,
                seg.end_ms,
                blob.sha256,
                blob.size_bytes,
                blob.relative_path,
            )
            == (v.start_ms, v.end_ms, v.digest, v.size, f"{rid.hex}/{v.name}"),
            "registration",
        )


def same_packets(archive, candidate):
    for original, compared in zip(archive, candidate, strict=True):
        require(
            original.packets > 0
            and (original.packets, original.payload)
            == (compared.packets, compared.payload),
            "packet-content",
        )


def prove_replay(folder, run, manifest, videos, check):
    # 这是独立的恢复证明，不颁发媒体回收资格。四毫秒间隔必须原样重现。
    require(run.state == "STOPPED" and not _verification_blocks(run), "state")
    require(not scan_media_gaps(folder, videos, 0, check_idle=check), "dual-gap")
    require(
        videos[0].start_ms == 0
        and videos[-1].end_ms == 349561
        and all(a.end_ms == b.start_ms for a, b in itertools.pairwise(videos)),
        "mkv-boundaries",
    )
    require(
        manifest["segments"][: len(videos)]
        == [[v.name, v.start_ms, v.end_ms, v.size] for v in videos],
        "header",
    )
    parts = manifest["segments"][len(videos) :]
    mkv = [(folder / v.name, v.start_ms, v.end_ms) for v in videos]
    ts = [(folder / name, left, right) for name, left, right, _ in parts]

    def unchanged():
        check()
        require(
            sealed_digest(folder / "manifest.json")
            == digest(manifest)
            == run.process_info["manifest_sha256"],
            "manifest",
        )
        for (name, _, _, size), expected in zip(
            manifest["segments"],
            [v.digest for v in videos] + manifest["spool_sha256"],
            strict=True,
        ):
            sha, *_, actual = _fingerprint(folder, name)
            require((sha, actual) == (expected, size), "media")

    unchanged()
    with TemporaryDirectory() as tmp:
        d = Path(tmp).resolve()
        proof, source = _materialize(folder, run, manifest, d, native=True)
        check()
        reconstructed = d / "archive.flv"
        with TemporaryFile(dir=d) as video, TemporaryFile(dir=d) as audio:
            _extract(folder, videos, video, audio)
            with source.open("rb") as src, reconstructed.open("xb") as target:
                _restore(src, video, audio, target)
        require(_fingerprint(d, reconstructed.name)[0] == proof.digest, "flv-roundtrip")
        normalized = d / "normalized.flv"
        _normalize(reconstructed, normalized)
        replay = d / "replay"
        replay.mkdir()
        check()
        _segment(normalized, replay)
        _check_segments(replay, manifest, videos)
        archive = _tracks(mkv, "matroska", replay=replay, check_idle=check)
        same_packets(archive, _tracks(ts, "mpegts", replay=replay, check_idle=check))
        same_packets(
            archive,
            _tracks(
                [(source, 0, videos[-1].end_ms)], "flv", replay=replay, check_idle=check
            ),
        )
        unchanged()
        verify_input(
            folder,
            run=str(run.id),
            session=str(run.session_id),
            fence=run.fence,
            evidence=proof,
        )
        print("native-ok", archive[0].packets, archive[1].packets, flush=True)


def check_files(folder, run, marker, m, videos, info, check, prove):
    check()
    publish(folder, "capture-input.json", marker)
    publish(folder, "manifest.json", m)
    copy = RecordingRun(
        id=run.id,
        session_id=run.session_id,
        fence=run.fence,
        run_no=run.run_no,
        state="STOPPED",
        started_at=run.started_at,
        ended_at=run.ended_at,
        process_info=info,
    )
    identity = RecordingRun(
        id=run.id,
        session_id=run.session_id,
        fence=run.fence,
        process_info={"start_ms": 0},
    )
    require(
        _final(folder, identity, digest(m), check_idle=check)
        == (videos, info["audio_batches"], False),
        "final",
    )
    records = _manifest(folder, copy, real=True)
    require(info["audio_batches"] == 12, "windows")
    check_boundaries(records)
    if prove:
        prove_replay(folder, copy, m, videos, check)


async def recover(database, root, sid, prove, apply):
    await require_idle(database)
    async with database.session() as db:
        rid = (
            await db.execute(
                select(RecordingRun.id).where(RecordingRun.session_id == sid)
            )
        ).scalar_one()
        live, run = await snapshot(db, sid, rid)
    folder = root / rid.hex
    check = idle_probe(database)
    with media_directory(folder):
        marker, m, videos = await asyncio.to_thread(prepare, root, live, run, check)
        info = confirmed(run, m)
        key = digest(
            [
                marker,
                m,
                sealed_digest(folder / "video.csv"),
                sealed_digest(folder / "spool.csv"),
            ]
        )
        async with database.session() as db:
            await registered(db, sid, rid, videos)
        print(
            "verified",
            len(videos),
            info["ts_count"],
            info["audio_batches"],
            info["last_end_ms"],
            flush=True,
        )
        if not (prove or apply):
            return
        require(prove or apply == key, "plan")
        await asyncio.to_thread(
            check_files, folder, run, marker, m, videos, info, check, prove
        )
        await require_idle(database)
        with claim_recorded_runs(root, live, [run]):
            async with database.session_factory.begin() as db:
                await db.execute(text("SET LOCAL lock_timeout='300ms'"))
                await db.get(Creator, live.creator_id, with_for_update=True)
                current, item = await snapshot(db, sid, rid, lock=True)
                require(
                    (current.creator_id, current.account_id, current.content_id)
                    == (live.creator_id, live.account_id, live.content_id)
                    and item.fence == run.fence
                    and item.ended_at == run.ended_at
                    and item.process_info == run.process_info,
                    "changed",
                )
                await registered(db, sid, rid, videos)
                require(not await recording_protected(db), "protected")
                item.process_info = info
                item.state = "STOPPED"
                db.add(
                    AuditLog(
                        actor="operator",
                        operation="recording.manifest_recovery",
                        object_id=sid,
                        changes={
                            "run": str(rid),
                            "previous_state": run.state,
                            "plan": key,
                            "manifest_sha256": info["manifest_sha256"],
                            "audio_batches": info["audio_batches"],
                        },
                    )
                )
                await db.flush()
                await registered(db, sid, rid, videos)
                await notify_session(
                    db,
                    current,
                    await db.scalar(select(func.clock_timestamp())),
                    control=True,
                )
    print("isolated-proof" if prove else "committed", key)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("session", type=UUID)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prove", action="store_true")
    mode.add_argument("--apply")
    args = parser.parse_args()
    require(hashlib.sha256(str(args.session).encode()).hexdigest() == SCOPE, "scope")
    os.umask(0o077)
    root = Path(os.environ["FININTEL_MEDIA_ROOT"])
    require(root.is_absolute() and root.resolve() == root, "root")
    settings = DatabaseSettings.from_environment()
    if args.prove:
        from sqlalchemy.engine import make_url

        url = make_url(settings.dsn)
        require(
            not url.host
            and str(url.query.get("host", "")).startswith("/")
            and set(os.listdir("/sys/class/net")) == {"lo"}
            and root == Path("/media")
            and os.environ.get("HS_OFFLINE_COPY") == "1",
            "isolation",
        )
    database = Database(settings)
    try:
        await recover(database, root, args.session, args.prove, args.apply)
    finally:
        await database.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:  # noqa: BLE001 只可输出脱敏位置，避免异常内容泄露
        import traceback

        lines = [
            (Path(x.filename).name, x.lineno)
            for x in traceback.extract_tb(exc.__traceback__)
            if x.filename == "<stdin>" or "finintel/" in x.filename
        ]
        print("blocked", type(exc).__name__, lines[-5:], file=sys.stderr)
        sys.exit(1)
