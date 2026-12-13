from __future__ import annotations

import json
import subprocess
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from .commands import playback_derivative_command
from .http_source import SourceHTTPServer

CHROME_PATH = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def build_playback_sample(
    video_segments: list[Path],
    output_root: Path,
    concat_path: Path,
    mp4_path: Path,
) -> dict[str, Any]:
    if not video_segments:
        raise ValueError("no video segments available for playback")
    concat_path.parent.mkdir(parents=True, exist_ok=True)
    mp4_path.parent.mkdir(parents=True, exist_ok=True)
    concat_path.write_text(
        "".join(f"file '{path.resolve()}'\n" for path in video_segments),
        encoding="utf-8",
    )
    result = subprocess.run(
        playback_derivative_command(concat_path, mp4_path),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    return {
        "command": playback_derivative_command(concat_path, mp4_path),
        "exit_code": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "sources": [str(path) for path in video_segments],
        "output": str(mp4_path),
        "size_bytes": mp4_path.stat().st_size if mp4_path.exists() else 0,
    }


def raw_range_check(url: str, output_path: Path) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"Range": "bytes=0-1023"})
    with urllib.request.urlopen(request, timeout=10) as response:
        body = response.read()
        result = {
            "status": response.status,
            "content_range": response.headers.get("Content-Range"),
            "content_length": response.headers.get("Content-Length"),
            "bytes_received": len(body),
        }
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def write_browser_page(server: SourceHTTPServer, output_root: Path) -> tuple[Path, str]:
    port = int(server.server_address[1])
    page_path = output_root / "browser" / "playback.html"
    page_path.parent.mkdir(parents=True, exist_ok=True)
    media_url = f"http://127.0.0.1:{port}/playback/sample.mp4"
    page_path.write_text(
        f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>POC-01 播放定位</title>
  <style>
    body {{ margin: 0; background: #111827; color: #f9fafb; font: 16px sans-serif; }}
    main {{ padding: 18px; }}
    video {{ width: 760px; max-width: 100%; background: #000; border: 2px solid #374151; }}
    pre {{ white-space: pre-wrap; color: #93c5fd; }}
  </style>
</head>
<body>
  <main>
    <h1>POC-01 合成录像播放与 seek</h1>
    <video id="video" muted playsinline preload="auto" controls src="/playback/sample.mp4"></video>
    <pre id="result">loading</pre>
  </main>
  <script>
    const video = document.getElementById('video');
    const result = document.getElementById('result');
    const state = {{
      media: {json.dumps(media_url)},
      ready: false,
      duration: null,
      seekTarget: null
    }};
    const render = () => {{
      result.textContent = JSON.stringify(state, null, 2);
      document.body.dataset.status = state.seeked ? 'ready' : (state.error ? 'error' : 'loading');
      if (state.currentTime !== undefined) {{
        document.body.dataset.currentTime = String(state.currentTime);
      }}
      if (state.duration !== undefined) document.body.dataset.duration = String(state.duration);
    }};
    const report = (stateName) => {{
      const params = new URLSearchParams({{
        status: stateName,
        duration: String(state.duration ?? ''),
        seekTarget: String(state.seekTarget ?? ''),
        currentTime: String(state.currentTime ?? ''),
        readyState: String(state.readyState ?? '')
      }});
      fetch('/browser-result?' + params.toString(), {{ keepalive: true }}).catch(() => {{}});
    }};
    video.addEventListener('loadedmetadata', () => {{
      state.ready = true;
      state.duration = video.duration;
      state.seekTarget = Math.min(15, Math.max(0, video.duration - 1));
      video.currentTime = state.seekTarget;
      render();
      report('metadata');
    }});
    video.addEventListener('seeked', () => {{
      state.seeked = true;
      state.currentTime = video.currentTime;
      state.readyState = video.readyState;
      render();
      report('ready');
    }});
    video.addEventListener('canplay', () => {{
      state.canplay = true;
      render();
    }});
    video.addEventListener('error', () => {{
      state.error = video.error ? {{ code: video.error.code, message: video.error.message }} : {{}};
      render();
      report('error');
    }});
    render();
  </script>
</body>
</html>
""",
        encoding="utf-8",
    )
    page_url = f"http://127.0.0.1:{port}/browser/playback.html"
    return page_path, page_url


def run_chromium_check(
    server: SourceHTTPServer,
    page_url: str,
    browser_root: Path,
    evidence_dir: Path,
) -> dict[str, Any]:
    browser_root.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    profile = browser_root / f"profile-{uuid.uuid4().hex[:8]}"
    screenshot_path = evidence_dir / "chromium-seek.png"
    command = [
        "/usr/bin/open",
        "-W",
        "-n",
        "-a",
        "Google Chrome",
        "--args",
        "--headless=new",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-default-apps",
        "--disable-extensions",
        "--disable-sync",
        "--metrics-recording-only",
        "--no-first-run",
        "--no-default-browser-check",
        "--host-resolver-rules=MAP * 127.0.0.1, EXCLUDE 127.0.0.1",
        "--autoplay-policy=no-user-gesture-required",
        "--user-data-dir",
        str(profile),
        "--virtual-time-budget=15000",
        "--window-size=900,650",
        f"--screenshot={screenshot_path}",
        page_url,
    ]
    launch_result = subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=45,
    )
    browser_results = server.state.browser_results_snapshot()
    results_path = evidence_dir / "chromium-results.json"
    results_path.write_text(
        json.dumps(browser_results, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    ready = any(result.get("status") == "ready" for result in browser_results)
    return {
        "chrome_path": str(CHROME_PATH),
        "launcher_command": command,
        "launcher_exit_code": launch_result.returncode,
        "ready": ready,
        "results": browser_results,
        "results_path": str(results_path),
        "screenshot_path": str(screenshot_path),
        "screenshot_exists": screenshot_path.exists(),
        "stdout_tail": launch_result.stdout[-2000:],
        "stderr_tail": launch_result.stderr[-2000:],
    }
