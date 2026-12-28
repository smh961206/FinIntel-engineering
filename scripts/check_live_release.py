"""逐实例核验容器与只读挂载，输出实际摘要及与工作树的差异。不会切换服务。"""

import hashlib
import json
from pathlib import Path

import worker_rollout as rollout

FILES = (
    "ai/runtime.py",
    "ai/budget.py",
    "ai/deepseek_correction.py",
    "ai/validation.py",
    "summary_numbers.py",
    "timeline/summary_view.py",
    "timeline/summary_tasks.py",
    "timeline/transcript_final.py",
    "timeline/analysis.py",
    "timeline/whole_session.py",
    "transcription/real_correction.py",
    "transcription/reading_layout_jobs.py",
    "runtime/worker.py",
    "runtime/service.py",
    "runtime/task_context.py",
    "runtime/api.py",
    "runtime/live_diagnostics.py",
    "db/local_retry.py",
    "call_diagnostics.py",
    "notice_pipeline.py",
)


def digests(path: Path) -> dict[str, str | None]:
    return {
        f: hashlib.sha256((path / f).read_bytes()).hexdigest()
        if (path / f).is_file()
        else None
        for f in FILES
    }


def main() -> None:
    expected = digests(Path(__file__).resolve().parents[1] / "backend/src/finintel")
    api, peers = rollout.inventory("api")
    report = {}
    for service in ("api", "scheduler", "worker", "batch-worker-1", "batch-worker-2"):
        entry = api if service == "api" else peers[service]
        folder = rollout.source(entry)
        full = rollout.source_digest(folder, entry.cid)
        actual = digests(folder / "finintel")
        report[service] = {
            "id": entry.cid,
            "tree": full,
            "files": actual,
            "different": [f for f in FILES if actual[f] != expected[f]],
        }
    rollout.require(rollout.inventory("api") == (api, peers), "核验时实例发生切换")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
