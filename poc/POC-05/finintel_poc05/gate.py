from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import importlib.metadata
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from .db_gate import run_db_gate
from .fingerprint import (
    THEMES,
    build_video_fixture,
    clip_media,
    compare_images,
    compare_video_pair,
    copy_with_metadata_changes,
    fingerprint_image_sequence,
    fingerprint_video,
    reencode_media,
    run_checked,
    write_cover,
    write_image_ppm,
)
from .models import (
    Decision,
    ImageSequenceFingerprint,
    PairAssessment,
    VideoFingerprint,
)
from .policy import (
    build_threshold_report,
    decide_images,
    decide_video,
    is_auto_merge,
    is_candidate,
    summarize_decisions,
)


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _version_line(command: list[str]) -> str:
    completed = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
        text=True,
    )
    if completed.returncode != 0:
        return f"unavailable(exit={completed.returncode})"
    return completed.stdout.splitlines()[0]


def _environment() -> dict[str, Any]:
    git_commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        text=True,
    )
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_count": os.cpu_count(),
        "python": sys.version.split()[0],
        "ffmpeg": _version_line(["ffmpeg", "-version"]),
        "ffprobe": _version_line(["ffprobe", "-version"]),
        "docker_server": _version_line(
            ["docker", "version", "--format", "{{.Server.Version}} {{.Server.Arch}}"]
        ),
        "psycopg": importlib.metadata.version("psycopg"),
        "git_commit": git_commit.stdout.strip() if git_commit.returncode == 0 else None,
        "docker_compose_file": "poc/POC-05/compose.yaml",
        "postgres_image": (
            "pgvector/pgvector:pg17@sha256:"
            "5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061"
        ),
        "data_origin": "fully synthetic locally generated signals and charts",
        "external_service_calls": 0,
        "paid_model_calls": 0,
    }


def _generate_video_fixtures(
    workspace: Path,
) -> tuple[
    list[VideoFingerprint],
    dict[str, VideoFingerprint],
]:
    fingerprints: list[VideoFingerprint] = []
    themes_by_key: dict[str, VideoFingerprint] = {}
    for theme_index, theme in enumerate(THEMES):
        theme_dir = workspace / theme.key
        theme_dir.mkdir(parents=True, exist_ok=True)
        body = (
            f"FinIntel synthetic transcript for {theme.title}. "
            f"The test scenario reports revenue growth of {12 + theme_index} percent, "
            f"earnings per share of {3.2 + theme_index:.1f}, and no investment advice."
        )
        cover_a = write_cover(
            theme_dir / "cover-a.bin",
            color=theme.accent,
            marker=theme_index * 10 + 1,
        )
        cover_b = write_cover(
            theme_dir / "cover-b.bin",
            color=theme.warning,
            marker=theme_index * 10 + 2,
        )
        base_path = build_video_fixture(workspace, theme=theme, variant="base")
        base = fingerprint_video(
            base_path,
            name=f"{theme.key}-base",
            title=theme.title,
            cover_sha256=cover_a,
            body_text=body,
        )
        themes_by_key[theme.key] = base
        fingerprints.append(base)

        exact_path = theme_dir / "exact-copy.mp4"
        copy_with_metadata_changes(
            base_path,
            exact_path,
            title=f"{theme.title} alternate platform title",
        )
        exact = fingerprint_video(
            exact_path,
            name=f"{theme.key}-exact-copy",
            title=f"{theme.title} alternate platform title",
            cover_sha256=cover_b,
            body_text=body,
        )
        fingerprints.append(exact)

        reencoded_path = theme_dir / "reencoded.mkv"
        reencode_media(base_path, reencoded_path)
        reencoded = fingerprint_video(
            reencoded_path,
            name=f"{theme.key}-reencoded",
            title=f"{theme.title} reencoded",
            cover_sha256=cover_b,
            body_text=body,
        )
        fingerprints.append(reencoded)

        clip_path = theme_dir / "clip.mp4"
        clip_media(base_path, clip_path)
        clip = fingerprint_video(
            clip_path,
            name=f"{theme.key}-clip",
            title=f"{theme.title} five second clip",
            cover_sha256=cover_b,
            body_text=body,
        )
        fingerprints.append(clip)

        for variant, label in (("chart", "chart-added"), ("subtitle", "subtitle-added")):
            variant_path = build_video_fixture(workspace, theme=theme, variant=variant)
            variant_fp = fingerprint_video(
                variant_path,
                name=f"{theme.key}-{label}",
                title=f"{theme.title} {label}",
                cover_sha256=cover_b,
                body_text=body,
            )
            fingerprints.append(variant_fp)

        bgm_path = build_video_fixture(
            workspace,
            theme=theme,
            variant="bgm",
            audio_music=True,
        )
        bgm = fingerprint_video(
            bgm_path,
            name=f"{theme.key}-bgm",
            title=f"{theme.title} background music",
            cover_sha256=cover_b,
            body_text=body,
        )
        fingerprints.append(bgm)
    return fingerprints, themes_by_key


def _generate_image_fixtures(
    workspace: Path,
) -> tuple[list[ImageSequenceFingerprint], ImageSequenceFingerprint, ImageSequenceFingerprint]:
    image_dir = workspace / "images"
    image_dir.mkdir(parents=True, exist_ok=True)
    ppm_paths: list[Path] = []
    png_paths: list[Path] = []
    bars = ((4, 8, 3, 6), (7, 2, 5, 3), (3, 6, 9, 2), (8, 5, 2, 7))
    colors = (
        ((18, 28, 52), (54, 180, 230)),
        ((36, 20, 44), (232, 96, 142)),
        ((18, 40, 28), (92, 210, 148)),
        ((44, 32, 16), (240, 170, 66)),
    )
    for index, (row_counts, palette) in enumerate(zip(bars, colors, strict=True)):
        ppm = image_dir / f"image-{index}.ppm"
        write_image_ppm(
            ppm,
            background=palette[0],
            accent=palette[1],
            bars=row_counts,
        )
        ppm_paths.append(ppm)
        png = image_dir / f"image-{index}.png"
        run_checked(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(ppm),
                "-frames:v",
                "1",
                str(png),
            ]
        )
        png_paths.append(png)
    body = "FinIntel synthetic four-image post: revenue chart, margin chart, cash flow, risk table."
    ppm_sequence = fingerprint_image_sequence(
        ppm_paths,
        name="image-sequence-ppm",
        body_text=body,
    )
    png_sequence = fingerprint_image_sequence(
        png_paths,
        name="image-sequence-png-lossless",
        body_text=body,
    )
    reversed_sequence = fingerprint_image_sequence(
        list(reversed(png_paths)),
        name="image-sequence-reversed",
        body_text=body,
    )
    return [ppm_sequence, png_sequence, reversed_sequence], png_sequence, reversed_sequence


def _video_assessment(
    *,
    pair_id: str,
    label: str,
    left: VideoFingerprint,
    right: VideoFingerprint,
    expected_decision: Decision,
    expected_auto_merge: bool,
    expected_candidate: bool,
) -> PairAssessment:
    signals = compare_video_pair(left, right)
    decision = decide_video(signals)
    return PairAssessment(
        pair_id=pair_id,
        label=label,
        left=left.name,
        right=right.name,
        expected_decision=expected_decision,
        expected_auto_merge=expected_auto_merge,
        decision=decision,
        signals=signals,
        auto_merge=is_auto_merge(decision),
        expected_candidate=expected_candidate,
        candidate_detected=is_candidate(decision),
    )


def _image_assessment(
    *,
    pair_id: str,
    label: str,
    left: ImageSequenceFingerprint,
    right: ImageSequenceFingerprint,
    expected_decision: Decision,
    expected_auto_merge: bool,
    expected_candidate: bool,
) -> PairAssessment:
    signals = compare_images(left, right)
    decision = decide_images(signals)
    return PairAssessment(
        pair_id=pair_id,
        label=label,
        left=left.name,
        right=right.name,
        expected_decision=expected_decision,
        expected_auto_merge=expected_auto_merge,
        decision=decision,
        signals=signals,
        auto_merge=is_auto_merge(decision),
        expected_candidate=expected_candidate,
        candidate_detected=is_candidate(decision),
    )


def _build_media_evidence(directory: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    with tempfile.TemporaryDirectory(prefix="finintel-poc05-media-") as temporary:
        workspace = Path(temporary)
        videos, themes = _generate_video_fixtures(workspace)
        images, png_sequence, reversed_sequence = _generate_image_fixtures(workspace)

        pair_assessments: list[PairAssessment] = []
        for theme in THEMES:
            by_prefix = {
                item.name: item for item in videos if item.name.startswith(f"{theme.key}-")
            }
            base = by_prefix[f"{theme.key}-base"]
            variants = (
                (
                    "exact-copy",
                    "exact_copy",
                    by_prefix[f"{theme.key}-exact-copy"],
                    Decision.AUTO_REUSE,
                    True,
                    True,
                ),
                (
                    "reencoded",
                    "reencoded",
                    by_prefix[f"{theme.key}-reencoded"],
                    Decision.CANDIDATE_REVIEW,
                    False,
                    True,
                ),
                (
                    "clip",
                    "clip",
                    by_prefix[f"{theme.key}-clip"],
                    Decision.CLIP_RELATION_CANDIDATE,
                    False,
                    True,
                ),
                (
                    "chart",
                    "chart_added",
                    by_prefix[f"{theme.key}-chart-added"],
                    Decision.AUDIO_REUSE_ONLY,
                    False,
                    False,
                ),
                (
                    "subtitle",
                    "subtitle_added",
                    by_prefix[f"{theme.key}-subtitle-added"],
                    Decision.AUDIO_REUSE_ONLY,
                    False,
                    False,
                ),
                (
                    "bgm",
                    "bgm_added",
                    by_prefix[f"{theme.key}-bgm"],
                    Decision.CANDIDATE_REVIEW,
                    False,
                    False,
                ),
            )
            for suffix, label, right, expected, expected_auto, expected_candidate in variants:
                pair_assessments.append(
                    _video_assessment(
                        pair_id=f"{theme.key}-{suffix}",
                        label=label,
                        left=base,
                        right=right,
                        expected_decision=expected,
                        expected_auto_merge=expected_auto,
                        expected_candidate=expected_candidate,
                    )
                )

        for left_theme, right_theme in zip(
            THEMES,
            (THEMES[1], THEMES[2], THEMES[0]),
            strict=True,
        ):
            pair_assessments.append(
                _video_assessment(
                    pair_id=f"different-{left_theme.key}-{right_theme.key}",
                    label="different_topic",
                    left=themes[left_theme.key],
                    right=themes[right_theme.key],
                    expected_decision=Decision.DISTINCT,
                    expected_auto_merge=False,
                    expected_candidate=False,
                )
            )

        pair_assessments.extend(
            [
                _image_assessment(
                    pair_id="image-pixel-reencode",
                    label="image_pixel_reencode",
                    left=images[0],
                    right=png_sequence,
                    expected_decision=Decision.AUTO_REUSE,
                    expected_auto_merge=True,
                    expected_candidate=True,
                ),
                _image_assessment(
                    pair_id="image-order-reversed",
                    label="image_order_reversed",
                    left=png_sequence,
                    right=reversed_sequence,
                    expected_decision=Decision.CANDIDATE_REVIEW,
                    expected_auto_merge=False,
                    expected_candidate=False,
                ),
            ]
        )

        write_fixture_manifest = {
            "video_count": len(videos),
            "image_sequence_count": len(images),
            "algorithms": {
                "file_exact": "sha256-raw-bytes-v1",
                "canonical_visual": "sha256-decoded-rgb24-v1",
                "canonical_audio": "sha256-decoded-pcm-s16le-16k-mono-v1",
                "visual_approximate": "poc05-dct32-8x8-phash-v1",
                "audio_approximate": "poc05-goertzel-8band-250ms-v1",
                "chromaprint": "not_run: fpcalc/chromaprint unavailable in offline environment",
            },
            "videos": [item.public_manifest() for item in videos],
            "image_sequences": [item.public_manifest() for item in images],
        }
        _write_json(directory / "fixture-manifest.json", write_fixture_manifest)

        matrix_rows = [item.as_dict() for item in pair_assessments]
        _write_json(directory / "pair-matrix.json", matrix_rows)
        with (directory / "pair-matrix.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                [
                    "pair_id",
                    "label",
                    "left",
                    "right",
                    "expected_decision",
                    "observed_decision",
                    "expected_auto_merge",
                    "auto_merge",
                    "expected_candidate",
                    "candidate_detected",
                    "exact_audio",
                    "exact_visual",
                    "exact_body",
                    "audio_mean_cosine",
                    "audio_match_ratio",
                    "visual_match_ratio",
                    "visual_median_hamming",
                ]
            )
            for item in pair_assessments:
                audio = item.signals.audio
                visual = item.signals.visual
                writer.writerow(
                    [
                        item.pair_id,
                        item.label,
                        item.left,
                        item.right,
                        item.expected_decision.value,
                        item.decision.value,
                        item.expected_auto_merge,
                        item.auto_merge,
                        item.expected_candidate,
                        item.candidate_detected,
                        item.signals.exact_audio,
                        item.signals.exact_visual,
                        item.signals.exact_body,
                        "" if audio is None else round(audio.mean_cosine, 6),
                        "" if audio is None else round(audio.matched_ratio, 6),
                        "" if visual is None else round(visual.match_ratio, 6),
                        "" if visual is None else round(visual.median_hamming, 6),
                    ]
                )

        metrics = summarize_decisions(pair_assessments)
        threshold_report = build_threshold_report(pair_assessments)
        _write_json(directory / "threshold-report.json", threshold_report)

        by_label: dict[str, list[PairAssessment]] = {}
        for item in pair_assessments:
            by_label.setdefault(item.label, []).append(item)

        checks: list[dict[str, Any]] = []

        def add_check(name: str, passed: bool, detail: str) -> None:
            checks.append({"name": name, "passed": passed, "detail": detail})

        add_check(
            "no_automatic_false_merge",
            all(not item.auto_merge or item.expected_auto_merge for item in pair_assessments),
            "automatic reuse is allowed only for verified exact canonical content",
        )
        add_check(
            "exact_safe_paths_auto_reuse",
            all(item.auto_merge for item in pair_assessments if item.expected_auto_merge),
            f"expected_auto={sum(1 for item in pair_assessments if item.expected_auto_merge)}",
        )
        add_check(
            "reencoded_and_clip_require_review",
            all(
                not item.auto_merge and item.candidate_detected
                for label in ("reencoded", "clip")
                for item in by_label[label]
            ),
            "all lossy reencodes and clips must remain candidate/review only",
        )
        add_check(
            "visual_delta_reuses_audio_only",
            all(
                item.decision is Decision.AUDIO_REUSE_ONLY
                for label in ("chart_added", "subtitle_added")
                for item in by_label[label]
            ),
            "exact audio plus changed visuals must not merge content",
        )
        add_check(
            "background_music_never_auto_merges",
            all(not item.auto_merge for item in by_label["bgm_added"]),
            f"decisions={[item.decision.value for item in by_label['bgm_added']]}",
        )
        add_check(
            "different_topics_not_merged",
            all(not item.auto_merge for item in by_label["different_topic"]),
            f"decisions={[item.decision.value for item in by_label['different_topic']]}",
        )
        add_check(
            "image_order_is_semantic",
            all(not item.auto_merge for item in by_label["image_order_reversed"]),
            "same unordered image set in reversed order must not auto merge",
        )

        media_summary = {
            "status": "passed" if all(item["passed"] for item in checks) else "failed",
            "checks": checks,
            "metrics": metrics,
            "threshold_status": threshold_report["sweep"]["status"],
        }
        return media_summary, {"checks": checks}


def _write_manifest(directory: Path) -> None:
    entries: list[str] = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.name == "MANIFEST.sha256":
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        entries.append(f"{digest}  {path.relative_to(directory).as_posix()}")
    (directory / "MANIFEST.sha256").write_text("\n".join(entries) + "\n", encoding="utf-8")


def run_gate(
    output: Path,
    *,
    dsn: str | None,
    schema_path: Path,
) -> dict[str, Any]:
    if output.exists():
        raise FileExistsError(f"refusing to overwrite existing output directory: {output}")
    output.mkdir(parents=True)
    started = dt.datetime.now(dt.UTC)
    environment = _environment()
    _write_json(output / "environment.json", environment)
    _write_json(
        output / "commands.json",
        {
            "checks": [
                "cd poc/POC-05",
                "uv lock --check",
                "uv run --offline ruff check finintel_poc05 tests",
                "uv run --offline ruff format --check finintel_poc05 tests",
                "uv run --offline mypy",
                "uv run --offline pytest -q",
            ],
            "full_gate": ["./scripts/poc05_run.sh /tmp/finintel-poc05-run"],
        },
    )
    media_summary, _ = _build_media_evidence(output)
    database_summary: dict[str, Any] | None = None
    if dsn is not None:
        database_summary = run_db_gate(dsn, schema_path)
        _write_json(output / "db03-concurrency.json", database_summary)
    overall_checks = list(media_summary["checks"])
    if database_summary is not None:
        overall_checks.extend(database_summary["checks"])
    else:
        overall_checks.append(
            {
                "name": "real_postgresql_concurrency_gate",
                "passed": False,
                "detail": "not run: no PostgreSQL DSN supplied",
            }
        )
    completed = dt.datetime.now(dt.UTC)
    summary = {
        "task_id": "POC-05",
        "status": "passed" if all(item["passed"] for item in overall_checks) else "failed",
        "started_at_utc": started.isoformat(),
        "completed_at_utc": completed.isoformat(),
        "elapsed_seconds": round((completed - started).total_seconds(), 3),
        "scope": "offline synthetic media and disposable local PostgreSQL 17",
        "media": media_summary,
        "database": None
        if database_summary is None
        else {
            "status": database_summary["status"],
            "server": database_summary["server"],
            "scenario": database_summary["scenario"],
            "timings_seconds": database_summary["timings_seconds"],
            "race_evidence": database_summary["race_evidence"],
        },
        "checks": overall_checks,
        "threshold_policy": "pending human review; approximate thresholds do not auto merge",
        "artifact_media_retained": False,
    }
    _write_json(output / "summary.json", summary)
    _write_manifest(output)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--dsn")
    parser.add_argument(
        "--schema",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "sql" / "001_poc05.sql",
    )
    args = parser.parse_args()
    output = args.output.resolve()
    schema_path = args.schema.resolve()
    summary = run_gate(output, dsn=args.dsn, schema_path=schema_path)
    print(
        f"{summary['status'].upper()}: POC-05 evidence={output} "
        f"elapsed={summary['elapsed_seconds']:.3f}s"
    )
    return 0 if summary["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
