"""显式离线验收。由 test_m1_pipeline.sh 创建临时 PG17，浏览器只读本地构建及进程内 API。"""

import asyncio
import csv
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import UUID

from browser_preflight import require_local_browser
from fastapi import FastAPI
from finintel.db.session import Database, DatabaseSettings
from finintel.live_read import build_live_router
from finintel.recording.lease import PgLeaseStore
from finintel.recording.playback import LivePlayback, build_playback_router
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor
from httpx import ASGITransport, AsyncClient
from live_fixture import create_live
from playwright.async_api import Browser, Route, async_playwright, expect

WEB = Path(__file__).resolve().parents[1]
ORIGIN = "https://replay.invalid"


def split(source: Path, root: Path) -> tuple[bytes, int, bytes]:
    """不重编码。丢弃中间一段模拟断流，以实际关键帧切点计算缺口。"""
    short = source.suffix.lower() == ".mkv"
    if (
        source.suffix.lower() not in {".mp4", ".mkv"}
        or not source.is_absolute()
        or source.is_symlink()
        or not source.is_file()
    ):
        raise ValueError("需要已授权的本地 MP4 或短 MKV 绝对路径")
    result = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-n",
            "-protocol_whitelist",
            "file",
            "-f",
            "matroska" if short else "mov",
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-t",
            "100",
            "-c",
            "copy",
            "-f",
            "segment",
            "-segment_times",
            "8,12" if short else "75,85",
            "-segment_list",
            "parts.csv",
            "-segment_list_type",
            "csv",
            "part-%d.ts",
        ],
        check=False,
        cwd=root,
        timeout=40,
        stderr=subprocess.DEVNULL,
    )
    if result.returncode:
        raise RuntimeError("本地录像切片失败")
    with (root / "parts.csv").open() as file:
        first, omitted, last = csv.reader(file)
    assert first[2] == omitted[1]
    assert omitted[2] == last[1]
    lost = round((Decimal(omitted[2]) - Decimal(omitted[1])) * 1000)
    assert lost > 0
    paths = [root / "part-0.ts", root / "part-2.ts"]
    if any(p.stat().st_size > 64 * 1024**2 for p in paths):
        raise ValueError("测试片超过单次录制上限")
    return paths[0].read_bytes(), lost, paths[1].read_bytes()


async def verify(
    browser: Browser, client: AsyncClient, bundle: Path, session: UUID, width: int, *, short: bool
) -> None:
    context = await browser.new_context(
        viewport={"width": width, "height": 850},
        has_touch=width < 768,
        is_mobile=width < 768,
        service_workers="block",
    )
    page = await context.new_page()
    page.set_default_timeout(12000)
    fixtures = json.loads(
        await asyncio.to_thread(
            subprocess.check_output,
            [
                "node",
                "--experimental-strip-types",
                "-e",
                'import("./src/test/fixtures.ts").then(x=>console.log(JSON.stringify(x)))',
            ],
            cwd=WEB,
        )
    )
    mocks = {
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/live-monitors": {"items": []},
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
    }
    api = f"/api/v1/live-sessions/{session}"
    playback = api + "/playback"
    index = LivePlayback.model_validate((await client.get(playback)).json())
    *prefix, b, gap, c = index.items
    assert [item.kind for item in (b, gap, c)] == ["VIDEO", "GAP", "VIDEO"]
    assert len(prefix) == (0 if short else 1)
    if prefix:
        assert prefix[0].kind == "VIDEO"
        assert prefix[0].end_ms == b.start_ms
    continuous_hls = bool(prefix) and not short
    assert b.end_ms == gap.start_ms
    assert gap.end_ms == c.start_ms
    requested: list[str] = []
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(type(e).__name__))

    async def intercept(route: Route) -> None:
        req = route.request
        path = urlsplit(req.url).path
        if not req.url.startswith(ORIGIN + "/") or req.method != "GET":
            errors.append("外部请求")
            await route.abort()
        elif path == f"/live/{session}":
            await route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/") and (bundle / path[1:]).resolve().is_relative_to(bundle):
            await route.fulfill(path=bundle / path[1:])
        elif path in mocks:
            await route.fulfill(json=mocks[path])
        elif path == "/api/v1/stream":
            await route.fulfill(status=204)
        elif path.startswith((api, "/api/v1/contents/")):
            headers = {k: v for k, v in req.headers.items() if k == "range"}
            res = await client.get(path, headers=headers)
            if path.startswith((playback + "/", api + "/archive-hls/")):
                requested.append(path.split("/")[-1])
                if res.status_code not in (200, 206):
                    errors.append(str(res.status_code))
            await route.fulfill(status=res.status_code, headers=dict(res.headers), body=res.content)
        else:
            errors.append("未模拟的请求")
            await route.abort()

    await context.route("**/*", intercept)
    await page.goto(f"{ORIGIN}/live/{session}")
    video = page.get_by_label("录像播放器")

    async def playing(segment: UUID | None) -> None:
        await page.wait_for_function(
            """id => {
          const v=document.querySelector('video');
          return v?.src.endsWith(id) && !v.paused && v.currentTime>0.2 &&
            v.readyState>=2 && v.videoWidth>0 && v.getVideoPlaybackQuality().totalVideoFrames>1
        }""",
            arg=str(segment),
        )

    async def playing_hls() -> None:
        await page.wait_for_function(
            """() => {
          const v=document.querySelector('video');
          return v?.src.startsWith('blob:') && !v.paused && v.currentTime>0.2 &&
            v.readyState>=2 && v.videoWidth>0 && v.getVideoPlaybackQuality().totalVideoFrames>1
        }"""
        )

    if prefix and width == 1440:
        # 首个非首片的画面不应因 AAC 预卷而整体后移。
        clip = await client.get(playback + "/" + str(b.segment_id))
        assert clip.status_code == 200
        output = await asyncio.to_thread(
            subprocess.check_output,
            [
                "ffprobe",
                "-v",
                "error",
                "-protocol_whitelist",
                "pipe",
                "-f",
                "mov",
                "-i",
                "pipe:0",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=start_time",
                "-of",
                "csv=p=0",
            ],
            input=clip.content,
            timeout=10,
        )
        start = Decimal(output.strip().decode())
        assert abs(start) <= Decimal("0.001"), start
        print("第二片视频起点(秒)", start, flush=True)
    await expect(video).not_to_have_attribute("controls", "")
    await page.get_by_role("button", name="播放视频", exact=True).click()
    if continuous_hls:
        await playing_hls()
        source = await video.get_attribute("src")
        assert source and source.startswith("blob:")
        await page.evaluate("window.__samePlaybackVideo=document.querySelector('video')")
        await video.evaluate(
            "v => {v.currentTime=Math.max(1, Math.min(59, v.duration-1))}"
        )
        await page.wait_for_function(
            """() => {
                const v=document.querySelector('video');
                return !v.paused && !v.seeking && v.currentTime>60.25
            }"""
        )
        assert "0.ts" in requested and "1.ts" in requested, requested
        assert await video.get_attribute("src") == source
        assert await page.evaluate("window.__samePlaybackVideo===document.querySelector('video')")
        await page.wait_for_function(
            """() => Math.abs(document.querySelector('input[type=range]').valueAsNumber-60300)<600"""
        )
        print("连续归档 HLS 跨过 60 秒片界，保持同一 video 与 MSE source", flush=True)
    else:
        for span in [*prefix, b]:
            await playing(span.segment_id)
            await page.wait_for_function(
                """start => {
                    const v=document.querySelector('video');
                    const rail=document.querySelector('input[type=range]');
                    return Math.abs(rail.valueAsNumber-start-v.currentTime*1000)<350
                }""",
                arg=span.start_ms,
            )
            duration = await video.evaluate("v => v.duration")
            print(
                "片长(ms)",
                span.end_ms - span.start_ms if span.end_ms else None,
                round(duration * 1000),
                flush=True,
            )
            await video.evaluate("v => {v.currentTime=v.duration-0.9}")
    if continuous_hls:
        await video.evaluate("v => {v.currentTime=v.duration-0.9}")
    await expect(page.get_by_text("此处断流，已停止回放")).to_be_visible()
    await expect(video).to_have_count(0)
    assert str(c.segment_id) not in requested
    await page.get_by_role("button", name="回看断流前").click()
    if continuous_hls:
        await playing_hls()
        program_start = prefix[0].start_ms
        expected = max(0, gap.start_ms - program_start) / 1000 - 3
    else:
        await playing(b.segment_id)
        expected = max(0, (gap.start_ms - b.start_ms) / 1000 - 3)
    await page.wait_for_function(
        """t => {const v=document.querySelector('video');
      return v && !v.seeking && v.currentTime >= t && v.currentTime < t+1}""",
        arg=expected,
    )
    await expect(page.get_by_text("此处断流，已停止回放")).to_be_visible()
    assert str(c.segment_id) not in requested
    await page.get_by_role("button", name="跳过缺口", exact=False).click()
    await playing(c.segment_id)
    slider = page.get_by_role("slider", name="会话回放位置")
    box = await slider.bounding_box()
    assert box
    assert gap.end_ms
    assert c.end_ms
    fraction = (gap.start_ms + gap.end_ms) / (2 * c.end_ms)
    await page.mouse.move(box["x"] + 7 + fraction * (box["width"] - 14), box["y"] + 12)
    await expect(page.get_by_role("tooltip")).to_contain_text("断流 ·")
    await page.get_by_role("button", name="断流 ·", exact=False).press("Enter")
    await expect(video).to_have_count(0)
    await expect(slider).to_have_value(str(gap.start_ms))
    # 断流区间是左闭右开，恢复点前一毫秒仍不应显示视频。
    await slider.fill(str(c.start_ms - 1))
    await expect(video).to_have_count(0)
    await slider.fill(str(c.start_ms))
    await expect(video).to_have_attribute("src", playback + "/" + str(c.segment_id))
    await slider.fill(str(b.start_ms + 1250))
    if continuous_hls:
        program_start = prefix[0].start_ms
        expected = (b.start_ms + 1250 - program_start) / 1000
        await page.wait_for_function(
            """t => {const v=document.querySelector('video');
            return v?.src.startsWith('blob:') && !v.seeking && v.readyState>=2 &&
             v.videoWidth>0 && Math.abs(v.currentTime-t)<0.02}""",
            arg=expected,
        )
    else:
        await page.wait_for_function(
            """id => {const v=document.querySelector('video');
            return v?.src.endsWith(id) && !v.seeking && v.readyState>=2 &&
             Math.abs(v.currentTime-1.25)<0.02}""",
            arg=str(b.segment_id),
        )
    assert await page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    assert not errors, errors
    print(
        width,
        "跨片",
        b.start_ms if prefix else "未覆盖",
        "断流",
        gap.start_ms,
        c.start_ms,
        "恢复成功",
        flush=True,
    )
    await context.close()


async def run(source: Path, bundle: Path) -> None:
    require_local_browser()

    async def fixture_session() -> None:
        return None

    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        with TemporaryDirectory() as tmp:
            root = await asyncio.to_thread(Path(tmp).resolve)
            left, lost, right = await asyncio.to_thread(split, source, root)
            creator, _, sid = await create_live(database)
            supervisor = RecorderSupervisor(root, PgLeaseStore(database))
            capture = await supervisor.capture(
                Session(sid, datetime.now(UTC)), creator, left, start_ms=0
            )
            end = capture.videos[-1].end_ms
            await supervisor.capture(
                capture.session.observe("LIVE", datetime.now(UTC), matched_session=sid),
                creator,
                right,
                start_ms=end + lost,
            )
            app = FastAPI()
            app.include_router(build_live_router(database, fixture_session), prefix="/api/v1")
            app.include_router(
                build_playback_router(database, fixture_session, root), prefix="/api/v1"
            )
            async with (
                AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN) as client,
                async_playwright() as pw,
            ):
                browser = await pw.chromium.launch(channel="chrome", chromium_sandbox=True)
                try:
                    for width in (1440, 390):
                        await verify(
                            browser,
                            client,
                            bundle,
                            sid,
                            width,
                            short=source.suffix.lower() == ".mkv",
                        )
                finally:
                    await browser.close()
    finally:
        await database.dispose()


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1]), Path(sys.argv[2]).resolve()))
