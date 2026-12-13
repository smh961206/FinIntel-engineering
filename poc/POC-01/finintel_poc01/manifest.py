from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from .models import utc_now
from .state import StateStore


def build_manifest(store: StateStore, session_id: str) -> dict[str, Any]:
    session = store.get_session(session_id)
    runs = store.list_runs(session_id)
    segments = store.list_segments(session_id)
    gaps = store.list_gaps(session_id)
    files: list[dict[str, Any]] = []
    for segment in segments:
        path = Path(str(segment["path"]))
        exists = path.is_file()
        files.append(
            {
                "segment_id": segment["id"],
                "run_id": segment["run_id"],
                "kind": segment["kind"],
                "sequence": segment["sequence"],
                "path": str(path),
                "exists": exists,
                "size_bytes_expected": segment["size_bytes"],
                "size_bytes_actual": path.stat().st_size if exists else None,
                "sha256": segment["sha256"],
                "status": segment["status"],
            }
        )
    return {
        "version": 1,
        "generated_at": utc_now(),
        "session": session,
        "runs": runs,
        "segments": segments,
        "files": files,
        "gaps": gaps,
        "sealed_file_count": sum(1 for item in files if item["exists"]),
        "missing_file_count": sum(1 for item in files if not item["exists"]),
    }


def write_manifest(
    store: StateStore,
    session_id: str,
    path: Path,
) -> dict[str, Any]:
    payload = build_manifest(store, session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)
    return payload


def compare_manifest_to_state(
    store: StateStore,
    session_id: str,
    path: Path,
) -> dict[str, Any]:
    if not path.exists():
        return {
            "manifest_existed": False,
            "db_segment_count": len(store.list_segments(session_id)),
            "missing_from_manifest": [],
            "missing_from_disk": [],
        }
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest_paths = {str(item["path"]) for item in manifest.get("files", [])}
    db_segments = store.list_segments(session_id)
    db_paths = {str(item["path"]) for item in db_segments}
    return {
        "manifest_existed": True,
        "db_segment_count": len(db_segments),
        "manifest_segment_count": len(manifest_paths),
        "missing_from_manifest": sorted(db_paths - manifest_paths),
        "missing_from_disk": sorted(
            str(item["path"]) for item in db_segments if not Path(str(item["path"])).is_file()
        ),
        "manifest_paths_without_db": sorted(manifest_paths - db_paths),
    }


class ManifestWriter:
    def __init__(
        self,
        store: StateStore,
        session_id: str,
        path: Path,
        interval_s: float = 1.0,
    ) -> None:
        self.store = store
        self.session_id = session_id
        self.path = path
        self.interval_s = interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name="poc01-manifest-writer",
            daemon=True,
        )

    def start(self) -> None:
        write_manifest(self.store, self.session_id, self.path)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        write_manifest(self.store, self.session_id, self.path)

    def _run(self) -> None:
        while not self._stop.wait(self.interval_s):
            write_manifest(self.store, self.session_id, self.path)
