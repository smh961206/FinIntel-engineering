"""只读验收本机已封存录像。使用独立浏览器会话，不启动采集或保存媒体。"""

import argparse
import hashlib
import json
import os
import time
from itertools import pairwise
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from browser_preflight import require_local_browser
from playwright.sync_api import BrowserContext, Page, expect, sync_playwright

ORIGIN = "http://127.0.0.1:8080"
API = ORIGIN + "/api/v1"


def check(condition: bool, reason: str) -> None:
    if not condition:
        raise RuntimeError(reason)


def authenticate(context: BrowserContext, password_file: Path) -> str:
    request = context.request
    session = request.get(API + "/session", max_redirects=0).json()
    if not session["authenticated"]:
        check(
            not password_file.is_symlink()
            and password_file.is_file()
            and password_file.stat().st_mode & 0o077 == 0,
            "需要仅本机用户可读的密码文件",
        )
        reply = request.post(
            API + "/session/login",
            max_redirects=0,
            headers={"Origin": ORIGIN, "X-CSRF-Token": session["csrf_token"]},
            data={"password": password_file.read_text().rstrip("\r\n")},
        )
        check(reply.status == 200, "本机登录失败，停止检查")
        session = reply.json()
    check(session["authenticated"], "本机登录未生效")
    return str(session["csrf_token"])


def verify_gaps(page: Page, spans: list[dict[str, Any]], index_url: str) -> None:
    slider = page.get_by_role("slider", name="会话回放位置")
    player = page.get_by_label("录像播放器")
    for left, right in pairwise(spans):
        check(left["end_ms"] == right["start_ms"], "时间线存在未标注空档或重叠")
    for i, gap in enumerate(spans):
        if gap["kind"] != "GAP":
            continue
        check(0 < i < len(spans) - 1, "缺口两侧不完整")
        before, after = spans[i - 1], spans[i + 1]
        check(before["kind"] == after["kind"] == "VIDEO", "缺口两侧不可播")
        start, end = gap["start_ms"], gap["end_ms"]
        check(end > start, "无效缺口")
        prefix = index_url.removeprefix(ORIGIN) + "/"
        slider.fill(str(max(before["start_ms"], start - 1200)))
        expect(player).to_have_attribute("src", prefix + str(UUID(before["segment_id"])))
        page.wait_for_function("""() => {const v=document.querySelector('video');
            return v && v.readyState>=2 && !v.seeking}""")
        player.evaluate("v => {v.muted=true;return v.play()}")
        if gap["gap_cause"] == "UNKNOWN" and gap["gap_precision"] == "PTS" and end - start <= 5:
            expected = prefix + str(UUID(after["segment_id"]))
            expect(player).to_have_attribute("src", expected, timeout=15000)
            page.wait_for_function(
                """ms => {
                    const v=document.querySelector('video[aria-label="录像播放器"]');
                    const rail=document.querySelector('input[aria-label="会话回放位置"]');
                    return v && !v.error && !v.paused && v.currentTime>0.25 &&
                        v.getVideoPlaybackQuality().totalVideoFrames>2 &&
                        rail && rail.valueAsNumber>ms &&
                        Math.abs(rail.valueAsNumber-ms-v.currentTime*1000)<300
                }""",
                arg=end,
            )
            player.evaluate("v=>v.pause()")
            print("自动衔接", start, end, "视频解码和时钟通过", flush=True)
            continue
        label = {
            "CAPTURE_PAUSE": "录制暂停",
            "DISCONNECT": "断流",
            "MANUAL_STOP": "手动停录",
        }.get(gap["gap_cause"], "录像缺口")
        expect(page.get_by_text(f"此处{label}，已停止回放")).to_be_visible(timeout=15000)
        expect(slider).to_have_value(str(start))
        expect(player).to_have_count(0)
        if gap["gap_precision"] == "WALL_CLOCK_ESTIMATE":
            expect(page.get_by_text("按本机时钟估算", exact=False)).to_be_visible()
        slider.fill(str(end - 1))
        expect(player).to_have_count(0)
        page.get_by_role("button", name="跳过缺口", exact=False).click()
        expect(player).to_have_attribute("src", prefix + str(UUID(after["segment_id"])))
        page.wait_for_function("""() => {const v=document.querySelector('video');
            return v && !v.paused && v.currentTime>0.1 && v.currentTime<3 &&
                v.getVideoPlaybackQuality().totalVideoFrames>2}""")
        print(label, "后片已解码播放", flush=True)
        player.evaluate("v=>v.pause()")
        slider.fill(str(end))
        expect(slider).to_have_value(str(end))
        page.wait_for_function("""() => {const v=document.querySelector('video');
            return v && !v.seeking && v.readyState>=2 && v.currentTime<0.025}""")
        print(label, start, end, gap["gap_precision"], "边界和恢复通过", flush=True)


def verify(context: BrowserContext, manifest: Path, width: int) -> int:
    record = json.loads(manifest.read_bytes())
    sid = UUID(record["session"])
    index_url = f"{API}/live-sessions/{sid}/playback"
    reply = context.request.get(index_url, max_redirects=0)
    check(reply.status == 200, "回放索引不可读")
    index = reply.json()
    check(index["session_id"] == str(sid), "索引归属不符")
    video = record["videos"][0]
    check(video["name"] == "video-000000.mkv", "首片名称无效")
    file = manifest.parent / video["name"]
    check(not file.is_symlink() and file.stat().st_size == video["size"], "首片大小不符")
    with file.open("rb") as stream:
        check(
            hashlib.file_digest(stream, "sha256").hexdigest() == video["digest"],
            "首片摘要不符",
        )
    spans = index["items"]
    hits = [
        s
        for s in spans
        if s["kind"] == "VIDEO"
        and (s["start_ms"], s["end_ms"]) == (video["start_ms"], video["end_ms"])
    ]
    check(len(hits) == 1, "找不到唯一匹配首片")
    clip_url = index_url + "/" + str(UUID(hits[0]["segment_id"]))
    part = context.request.get(clip_url, headers={"Range": "bytes=0-31"}, max_redirects=0)
    check(
        part.status == 206 and part.body()[4:8] == b"ftyp",
        f"MP4 Range 验证失败 HTTP {part.status}",
    )
    page = context.new_page()
    page.add_init_script(
        "document.addEventListener('loadstart',e=>{if(e.target instanceof HTMLVideoElement)"
        "e.target.muted=true},true)"
    )
    page.set_default_timeout(45000)
    statuses: list[int] = []
    page.on(
        "response",
        lambda res: statuses.append(res.status) if res.url == clip_url else None,
    )
    page.goto(f"{ORIGIN}/live/{sid}", wait_until="domcontentloaded")
    player = page.get_by_label("录像播放器")
    if spans[0] != hits[0]:
        page.get_by_role("slider", name="会话回放位置").fill(str(video["start_ms"]))
    expect(player).to_have_attribute("src", clip_url.removeprefix(ORIGIN))
    player.evaluate("v => {v.muted=true;return v.play()}")
    page.wait_for_function("""() => {const v=document.querySelector('video');
      return v && v.readyState>=2 && !v.paused && v.currentTime>0.4 &&
       v.videoWidth>0 && v.getVideoPlaybackQuality().totalVideoFrames>2}""")
    duration = player.evaluate("v => v.duration")
    if len(spans) == 1 and duration <= 60:
        page.wait_for_function(
            "() => document.querySelector('video')?.ended",
            timeout=round(duration * 1000) + 15000,
        )
        frames = player.evaluate("v => v.getVideoPlaybackQuality().totalVideoFrames")
        check(frames > 2, "没有完整播放证据")
        print(width, "首片自然播完，视频帧数", frames, flush=True)
    target = (video["end_ms"] - video["start_ms"]) // 2
    player.evaluate("v=>v.pause()")
    page.get_by_role("slider", name="会话回放位置").fill(str(video["start_ms"] + target))
    page.wait_for_function(
        """ms => {const v=document.querySelector('video');
       return v && !v.seeking && v.readyState>=2 && Math.abs(v.currentTime*1000-ms)<25}""",
        arg=target,
    )
    check(bool(statuses) and all(x in (200, 206) for x in statuses), "浏览器媒体请求失败")
    print(
        width,
        "视频段",
        sum(s["kind"] == "VIDEO" for s in spans),
        "缺口",
        sum(s["kind"] == "GAP" for s in spans),
        "时长毫秒",
        round(duration * 1000),
        "定位毫秒",
        target,
        "响应",
        statuses,
        flush=True,
    )
    verify_gaps(page, spans, index_url)
    # 恢复后仍按会话时钟定位，跨过正常片界时应自动续播。
    for left, right in pairwise(spans):
        if left["kind"] != "VIDEO" or right["kind"] != "VIDEO":
            continue
        boundary = right["start_ms"]
        if boundary - left["start_ms"] < 2000:
            continue
        slider = page.get_by_role("slider", name="会话回放位置")
        slider.fill(str(boundary - 1500))
        prefix = index_url.removeprefix(ORIGIN) + "/"
        expect(player).to_have_attribute("src", prefix + str(UUID(left["segment_id"])))
        player.evaluate("v => {v.muted=true;return v.play()}")
        expect(player).to_have_attribute(
            "src", prefix + str(UUID(right["segment_id"])), timeout=45000
        )
        page.wait_for_function(
            """ms => {
            const v=document.querySelector('video');
            const slider=document.querySelector('input[type=range]');
            return v && !v.paused && v.currentTime>0.3
                && v.getVideoPlaybackQuality().totalVideoFrames>2
                && slider && Math.abs(slider.valueAsNumber-ms-v.currentTime*1000)<300
        }""",
            arg=boundary,
        )
        print(width, "自动跨片及会话时钟通过", boundary, flush=True)
        break
    page.close()
    return sum(s["kind"] == "GAP" and s["gap_cause"] == "DISCONNECT" for s in spans)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--password-file", required=True, type=Path)
    parser.add_argument(
        "--require-disconnect", action="store_true", help="缺少断流回放样本时退出 3"
    )
    args = parser.parse_args()
    require_local_browser()
    counts: list[int] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            for width in (1440, 390):
                if width == 390:
                    # 让上一视口取消的 Range 请求释放服务端转封装槽位。
                    time.sleep(5)
                context = browser.new_context(
                    service_workers="block",
                    viewport={"width": width, "height": 850},
                    has_touch=width < 768,
                    is_mobile=width < 768,
                )
                context.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if route.request.url.startswith(ORIGIN + "/")
                        else route.abort()
                    ),
                )
                token = authenticate(context, args.password_file)
                try:
                    counts.append(verify(context, args.manifest, width))
                finally:
                    logout = context.request.post(
                        API + "/session/logout",
                        headers={
                            "Origin": ORIGIN,
                            "X-CSRF-Token": token,
                            "Idempotency-Key": str(uuid4()),
                        },
                        max_redirects=0,
                    )
                    context.close()
                    check(logout.ok, "验收会话未正常退出")
        finally:
            browser.close()
    if args.require_disconnect and not all(counts):
        print("没有可验证的断流回放样本")
        raise SystemExit(3)


if __name__ == "__main__":
    if os.getenv("DEBUG") or os.getenv("PWDEBUG"):
        raise SystemExit("请关闭调试日志")
    main()
