"""只读验收本机已封存录像。使用独立浏览器会话，不启动采集或保存媒体。"""

import argparse
import hashlib
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

from playwright.sync_api import BrowserContext, expect, sync_playwright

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


def verify(context: BrowserContext, manifest: Path, width: int) -> None:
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
        check(hashlib.file_digest(stream, "sha256").hexdigest() == video["digest"], "首片摘要不符")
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
    check(part.status == 206 and part.body()[4:8] == b"ftyp", "MP4 Range 验证失败")
    page = context.new_page()
    page.set_default_timeout(15000)
    statuses: list[int] = []
    page.on("response", lambda res: statuses.append(res.status) if res.url == clip_url else None)
    page.goto(f"{ORIGIN}/live/{sid}", wait_until="domcontentloaded")
    page.get_by_role("button", name="媒体回放", exact=False).click()
    player = page.get_by_label("录像播放器")
    if spans[0] != hits[0]:
        page.get_by_role("slider").fill(str(video["start_ms"]))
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
    page.get_by_role("slider").fill(str(video["start_ms"] + target))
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
    page.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--password-file", required=True, type=Path)
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            for width in (1440, 390):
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
                    verify(context, args.manifest, width)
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


if __name__ == "__main__":
    if os.getenv("DEBUG") or os.getenv("PWDEBUG"):
        raise SystemExit("请关闭调试日志")
    main()
