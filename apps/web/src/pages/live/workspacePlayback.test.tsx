import { useRef, useState } from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation, Link } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { TabIdentityContext } from "../../stores/tabState";
import { Playback } from "./Playback";
import { playbackView } from "./playbackTime";
import { WorkspacePlaybackContext, useWorkspacePlayback, useTabAudio } from "./workspacePlayback";

const first = "/live/first";
const second = "/live/second";

function Player({ path }: { path: string }) {
  return (
    <Playback
      title={path === first ? "晨间复盘" : "午间复盘"}
      playback={playbackView({
        session_id: path.slice(6),
        items: [
          { kind: "VIDEO", segment_id: "A", start_ms: 0, end_ms: 12000 },
          { kind: "VIDEO", segment_id: "B", start_ms: 12000, end_ms: 24000 },
        ],
      })}
      start={null}
      onReview={() => {}}
      onPosition={() => {}}
      onLive={() => {}}
      recording={false}
      archivePending={false}
      liveConfirmed={false}
      retrying={false}
    />
  );
}

function AudioToggle({ path }: { path: string }) {
  const audio = useTabAudio(path);
  return audio ? (
    <button aria-pressed={audio.muted} onClick={audio.toggle}>
      {path}静音
    </button>
  ) : null;
}

function Example() {
  const { pathname } = useLocation();
  const workspace = useRef<HTMLDivElement>(null);
  const [closed, setClosed] = useState(false);
  const [restricted, setRestricted] = useState(false);
  const currentOutlet = pathname === "/" ? null : <Player path={pathname} />;
  const tabs = (closed ? [second] : [first, second]).map((path) => ({ path, title: path }));
  const { pinned, controls, bar } = useWorkspacePlayback({
    workspace,
    currentIdentity: pathname,
    currentPath: pathname,
    currentOutlet,
    tabs,
  });
  const entries: { identity: string; node: React.ReactNode }[] = [
    { identity: pathname, node: currentOutlet },
  ];
  if (pinned && pinned.identity !== pathname) entries.push(pinned);
  return (
    <WorkspacePlaybackContext.Provider value={controls}>
      <Link to="/">首页</Link>
      <Link to={second}>第二场</Link>
      <button onClick={() => setClosed(!closed)}>{closed ? "重开" : "关闭"}第一场</button>
      <button onClick={() => setRestricted(true)}>撤回权限</button>
      {tabs.map((tab) => (
        <AudioToggle key={tab.path} path={tab.path} />
      ))}
      {bar}
      <div ref={workspace}>
        {entries.map(({ identity, node }) => (
          <div
            key={identity}
            data-pip-outlet={identity === pathname ? "active" : "background"}
            aria-hidden={identity !== pathname}
          >
            <TabIdentityContext value={identity}>
              {restricted && identity === first ? null : node}
            </TabIdentityContext>
          </div>
        ))}
      </div>
    </WorkspacePlaybackContext.Provider>
  );
}

function setup() {
  render(
    <MemoryRouter initialEntries={[first]}>
      <Example />
    </MemoryRouter>,
  );
  return current();
}

function current() {
  const video = document.querySelector<HTMLVideoElement>(
    '[data-pip-outlet="active"] video:not([hidden])',
  );
  if (!video) throw new Error("当前播放片段不存在");
  return video;
}

function click(name: string) {
  if (name === "允许后台播放")
    fireEvent.click(screen.getByRole("button", { name: "更多播放选项" }));
  fireEvent.click(screen.getByRole("button", { name }));
}

function start(video: HTMLVideoElement) {
  Object.defineProperty(video, "paused", { value: false, configurable: true });
  fireEvent.playing(video);
}

beforeEach(() => {
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(function (
    this: HTMLMediaElement,
  ) {
    Object.defineProperty(this, "paused", { value: true, configurable: true });
    this.dispatchEvent(new Event("pause"));
  });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("默认切走暂停并卸载，后台选项只在用户主动开启后复用同一个视频", () => {
  const original = setup();
  start(original);
  fireEvent.click(screen.getByText("第二场"));
  expect(original.paused).toBe(true);
  expect(original.isConnected).toBe(false);
  const next = current();
  start(next);
  click("允许后台播放");
  fireEvent.click(screen.getByText("首页"));
  expect(next.isConnected).toBe(true);
  expect(document.querySelectorAll("video:not([hidden])")).toHaveLength(1);
  expect(screen.getByRole("region", { name: "后台播放器" })).toHaveTextContent("午间复盘");
  click("暂停后台播放");
  expect(next.paused).toBe(true);
  const play = vi.spyOn(next, "play");
  click("继续后台播放");
  expect(play).toHaveBeenCalledOnce();
  start(next);
  click("后台静音");
  expect(next.muted).toBe(true);
  expect(localStorage.getItem("finintel.live.muted")).toBeNull();
  click("返回播放页面 午间复盘");
  expect(current()).toBe(next);
  expect(screen.queryByRole("region", { name: "后台播放器" })).toBeNull();
  click("允许后台播放");
  fireEvent.click(screen.getByText("首页"));
  expect(next.isConnected).toBe(false);
});

it("静音播放和预载不抢声音，当前视频解除静音后暂停另一场", () => {
  const original = setup();
  start(original);
  click("允许后台播放");
  click(second + "静音");
  fireEvent.click(screen.getByText("第二场"));
  const other = current();
  expect(other.muted).toBe(true);
  start(other);
  expect(original.paused).toBe(false);
  const preload = document.querySelector<HTMLVideoElement>(
    '[data-pip-outlet="active"] video[hidden]',
  );
  if (!preload) throw new Error("未预载下一片段");
  expect(preload.muted).toBe(true);
  fireEvent.playing(preload);
  expect(original.paused).toBe(false);
  click(second + "静音");
  fireEvent.volumeChange(other);
  expect(original.paused).toBe(true);
  expect(other.paused).toBe(false);
  expect(preload.muted).toBe(true);
  expect(screen.getByRole("button", { name: "继续后台播放" })).toBeVisible();
  click("结束后台播放");
  expect(original.isConnected).toBe(false);
  expect(other.paused).toBe(false);
});

it("标签静音跨连续换片，播放器主动取消同步标签且继续沿用播放器本地偏好", () => {
  const video = setup();
  start(video);
  const warm = document.querySelector("video[hidden]");
  click(first + "静音");
  expect(video.muted).toBe(true);
  expect(localStorage.getItem("finintel.live.muted")).toBeNull();
  fireEvent.ended(video);
  expect(current()).toBe(warm);
  expect(current().muted).toBe(true);
  click("取消静音");
  expect(screen.getByRole("button", { name: first + "静音" })).toHaveAttribute(
    "aria-pressed",
    "false",
  );
  expect(localStorage.getItem("finintel.live.muted")).toBe("0");
});

it.each(["关闭第一场", "撤回权限"])("%s 后释放后台媒体和浮条", (reason) => {
  const video = setup();
  start(video);
  click("允许后台播放");
  click(first + "静音");
  fireEvent.click(screen.getByText("首页"));
  click(reason);
  expect(video.isConnected).toBe(false);
  expect(video.paused).toBe(true);
  expect(screen.queryByRole("region", { name: "后台播放器" })).toBeNull();
  if (reason === "关闭第一场") {
    click("重开第一场");
    expect(screen.getByRole("button", { name: first + "静音" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  }
});

it.each([true, false])("画中画换片未上报退出时按后台许可处理（许可 %s）", (allowed) => {
  const video = setup();
  start(video);
  if (allowed) click("允许后台播放");
  fireEvent(video, new Event("enterpictureinpicture"));
  fireEvent.click(screen.getByText("首页"));
  expect(video.isConnected).toBe(true);
  expect(screen.queryByRole("region", { name: "后台播放器" })).toBeNull();
  const warm = document.querySelector("video[hidden]");
  fireEvent.ended(video);
  expect(video.isConnected).toBe(false);
  expect(warm?.isConnected).toBe(allowed);
  expect(!!screen.queryByRole("region", { name: "后台播放器" })).toBe(allowed);
});
