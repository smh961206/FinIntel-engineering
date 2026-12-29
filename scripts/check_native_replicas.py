"""M1-05 单次授权的本机只读核验。每次只检查已明确指定的一次连续 FLV 录制。"""

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from types import FrameType
from typing import Any
from uuid import UUID

import check_live_recovery as guard

from finintel.db.models import RecordingRun
from finintel.recording.access import media_directory
from finintel.recording.cleanup_preview import _verification_blocks, inspect_run
from finintel.recording.equivalence import NativeComparison, verify_native_replicas
from finintel.recording.independent import NAME, Seal, prepare
from finintel.recording.input_journal import InputEvidence, verify_input
from finintel.recording.replicas import _fingerprint, read_archive_manifest

# 不向命令行返回录制地址、账号、文件路径或完整 process_info。
_QUERY = """
BEGIN READ ONLY;
SET LOCAL ROLE finintel_app;
SET LOCAL lock_timeout='300ms';
SET LOCAL statement_timeout='3s';
SELECT json_build_object('id',r.id,'fence',r.fence,'state',r.state,
 'info',(SELECT jsonb_object_agg(k,r.process_info->k) FROM unnest(ARRAY[
 'start_ms','last_end_ms','manifest','manifest_sha256','input_capture','media_gaps',
 'media_gap_validation','media_validation_state','pending_final_sha256','tail_unverified',
 'audio_unverified_batches','raw_recovery','ts_recovery','video_backfill','stop_error_stage',
 'reclaimed_manifest_sha256','recovered_video_end_ms','independent_video_recovery']) k),
 'videos',(SELECT jsonb_agg(jsonb_build_array(m.start_ms,m.end_ms,b.sha256,b.size_bytes,
 b.relative_path) ORDER BY m.sequence_no) FROM finintel.media_segments m
 JOIN finintel.media_artifacts a ON a.id=m.artifact_id
 JOIN finintel.media_blobs b ON b.id=a.blob_id
 WHERE m.run_id=r.id AND m.track='video' AND a.released_at IS NULL
 AND a.content_id=s.content_id AND b.deleted_at IS NULL AND b.state='ready'))
 FROM finintel.recording_runs r JOIN finintel.live_sessions s ON s.id=r.session_id
 WHERE s.id=:'session' AND r.run_no=:'number'
 AND s.state='CLOSED' AND s.platform_state='OFFLINE' AND s.ended_at IS NOT NULL
 AND r.ended_at IS NOT NULL AND r.state='STOPPED'
 AND r.process_info @> '{"synthetic":false,"continuous":true,"input_protocol":"FLV"}'
 AND r.process_info->>'deferred_archive' IS NULL
 AND r.process_info->>'video_tail_recovery' IS NULL
 AND NOT EXISTS(SELECT 1 FROM finintel.settings WHERE key IN
 ('history.deleted.live.'||s.id::text,'recording.reclaim.v1.'||s.id::text))
 AND NOT EXISTS(SELECT 1 FROM finintel.recording_gaps
 WHERE session_id=s.id AND reason='MEDIA_DISCONTINUITY');
COMMIT;
"""


def _read(db: str, query: str, *args: str) -> dict[str, Any]:
    raw = guard.docker(
        "exec",
        "-i",
        db,
        "psql",
        "-XwAtq",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        "postgres",
        "-d",
        "finintel",
        *args,
        query=query,
    )
    if not raw:
        raise ValueError("不符合只读核验条件")
    result: dict[str, Any] = json.loads(raw)
    return result


_PROFILE = """
(version 1)
(allow default)
(deny network*)
(deny file-read* (subpath (param "MEDIA")))
(deny file-write* (require-not (subpath (param "OUTPUT"))))
"""


@dataclass(frozen=True)
class IndependentProof:
    envelope_bytes: int
    flv_bytes: int
    parts: int
    pieces: int


def _isolated(root: Path, temp: Path, seal: Seal, size: int) -> None:
    # 禁止子进程及 FFmpeg 访问原始媒体。父进程保留保护检查和最后的逐件比对。
    worker = Path(__file__).resolve().with_name("independent_rebuild.py")
    cmd = [
        "/usr/bin/sandbox-exec",
        "-D",
        "MEDIA=" + str(root),
        "-D",
        "OUTPUT=" + str(temp / "output"),
        "-p",
        _PROFILE,
        sys.executable,
        "-B",
        "-P",
        str(worker),
        str(root),
    ]
    env = {
        "PYTHONPATH": str(worker.parents[1] / "backend/src"),
        "PATH": os.environ["PATH"],
        "TMPDIR": str(temp / "output"),
        "HOME": str(temp / "output"),
    }
    with subprocess.Popen(
        cmd,
        cwd=temp,
        env=env,
        start_new_session=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as child:
        try:
            child.communicate(json.dumps(asdict(seal)).encode(), timeout=max(600, size / 1024**2))
        except BaseException:
            # 护栏中断时同时终止本次隔离 FFmpeg，不能遗留后台读取。
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
            raise
        if child.returncode:
            raise ValueError("隔离重建失败")


def independent_check(folder: Path, run: RecordingRun) -> IndependentProof:
    with TemporaryDirectory() as scratch:
        temp = Path(scratch).resolve()
        bundle, output = temp / "bundle", temp / "output"
        bundle.mkdir()
        output.mkdir()
        seal = prepare(folder, run, bundle)
        proof = InputEvidence.from_metadata(run.process_info["input_capture"])
        _isolated(folder.parent, temp, seal, proof.size)
        manifest, videos, _ = read_archive_manifest(folder, run)
        if manifest["input_capture"] != proof.metadata():
            raise ValueError("复核期间输入证据变化")
        verify_input(folder, run=seal.run, session=seal.session, fence=seal.fence, evidence=proof)
        pieces = manifest["segments"][len(videos) :]
        for name in [*(part.name for part in proof.paths(folder)), *(row[0] for row in pieces)]:
            original, *_, size = _fingerprint(folder, name)
            rebuilt, *_, length = _fingerprint(output, name)
            if (original, size) != (rebuilt, length):
                raise ValueError("逐件对照不一致")
        for video in videos:
            if _fingerprint(folder, video.name)[0] != video.digest:
                raise ValueError("正式录像发生变化")
        return IndependentProof(
            (bundle / NAME).stat().st_size, proof.size, len(proof.paths(folder)), len(pieces)
        )


def check(
    session: UUID, number: int, *, independent: bool = False
) -> NativeComparison | IndependentProof:
    db = guard.target()
    root = guard.ROOT / "data/finintel-demo/media"
    mount = guard.docker(
        "inspect",
        "--format",
        '{{range .Mounts}}{{if eq .Destination "/data/media"}}'
        "{{.Type}} {{.RW}} {{.Source}}{{end}}{{end}}",
        guard.PROJECT + "-api-1",
    )
    if root.resolve(strict=True) != root or mount != "bind false " + str(root):
        raise ValueError("未确认本机媒体目录")

    def idle(*_: int | FrameType | None) -> None:
        status = _read(db, guard.CHECK)
        if not status.get("time") or status.get("objects") != []:
            raise RuntimeError("录制受保护")
        # 单次定时，避免慢查询期间信号重入。检查失败会中断正在等待的子进程。
        signal.setitimer(signal.ITIMER_REAL, 2.5)

    def snapshot() -> dict[str, Any]:
        return _read(db, _QUERY, "-v", f"session={session}", "-v", f"number={number}")

    old = signal.signal(signal.SIGALRM, idle)
    try:
        idle()
        before = snapshot()
        run = RecordingRun(
            id=UUID(before["id"]),
            session_id=session,
            run_no=number,
            fence=before["fence"],
            state=before["state"],
            process_info=before["info"],
        )
        if _verification_blocks(run):
            raise ValueError("保护生效")
        folder = root / run.id.hex
        with media_directory(folder):
            inspect_run(folder, run, deadline=time.monotonic() + 2, remaining=8192)
            _, videos, _ = read_archive_manifest(folder, run)
            if before["videos"] != [
                [v.start_ms, v.end_ms, v.digest, v.size, run.id.hex + "/" + v.name] for v in videos
            ]:
                raise ValueError("录像登记与清单不符")
            result = (
                independent_check(folder, run)
                if independent
                else verify_native_replicas(folder, run)
            )
        if snapshot() != before:
            raise ValueError("登记发生变化")
        idle()
        return result
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", type=UUID, required=True)
    parser.add_argument("--run", type=int, required=True)
    parser.add_argument(
        "--independent", action="store_true", help="仅用 MKV 和封装文件在隔离进程重建 FLV 与 TS"
    )
    args = parser.parse_args()
    os.umask(0o077)
    os.nice(12)
    try:
        result = check(args.session, args.run, independent=args.independent)
    except (
        ValueError,
        OSError,
        RuntimeError,
        subprocess.SubprocessError,
        ArithmeticError,
        KeyError,
        TypeError,
        IndexError,
    ):
        print("核验停止。录制保护、登记、媒体或重建证据未通过，保留所有原件。")
        return 2
    if isinstance(result, IndependentProof):
        print(
            json.dumps(
                {
                    "运行": args.run,
                    "封装文件字节": result.envelope_bytes,
                    "原始输入字节": result.flv_bytes,
                    "逐字节匹配FLV分卷": result.parts,
                    "逐字节匹配TS": result.pieces,
                    "原件隔离": True,
                    "可据此清理": False,
                },
                ensure_ascii=False,
            )
        )
        return 0
    print(
        json.dumps(
            {
                "运行": args.run,
                "视频包": result.video.packets,
                "音频包": result.audio.packets,
                "依赖原始封装字节": result.replay.envelope_bytes,
                "逐字节匹配TS": result.replay.exact_ts,
                "TS音视频等价": result.ts_equal,
                "原始输入音视频等价": result.input_equal,
                "可据此清理": False,
            },
            ensure_ascii=False,
        )
    )
    return 0 if result.ts_equal and result.input_equal else 1


if __name__ == "__main__":
    raise SystemExit(main())
