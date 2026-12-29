import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";
import { PlaybackBar } from "./PlaybackBar";
import { tabIdentity, type AppTab } from "../../stores/layoutStore";
import { useTabIdentity } from "../../stores/tabState";
import {
  markIntentionalPictureInPictureExit,
  takeIntentionalPictureInPictureExit,
} from "./pictureInPicture";

interface Outlet {
  identity: string;
  path: string;
  node: ReactNode;
  width: number | null;
  picture: HTMLVideoElement | null;
  background: boolean;
}

interface AudioChoice {
  muted: boolean;
  override: boolean;
}
interface Controls {
  pinned: Outlet | null;
  current: string;
  audio: ReadonlyMap<string, AudioChoice>;
  setAudio: (id: string, muted: boolean, override: boolean) => void;
  allow: (id: string, enable: boolean) => void;
  release: (id: string) => void;
  detachPicture: (video: HTMLVideoElement) => void;
  slot: HTMLElement | null;
}

export const WorkspacePlaybackContext = createContext<Controls | null>(null);

function exitPicture(video: HTMLVideoElement | null) {
  if (
    !video ||
    document.pictureInPictureElement !== video ||
    typeof document.exitPictureInPicture !== "function"
  )
    return;
  markIntentionalPictureInPictureExit(video);
  void document.exitPictureInPicture().catch(() => undefined);
}

function audible(video: HTMLVideoElement) {
  return !video.hidden && !video.muted && !video.paused && !video.ended && video.volume > 0;
}

// 只处理工作区内真正发声的当前片，预载、静音自动播放和画中画均沿用原视频节点。
function onSound(event: Event) {
  const element = event.currentTarget;
  const video = event.target;
  if (!(element instanceof HTMLElement) || !(video instanceof HTMLVideoElement) || !audible(video))
    return;
  for (const other of element.querySelectorAll("video")) {
    if (other !== video && audible(other)) other.pause();
  }
}

export function useWorkspacePlayback({
  workspace,
  currentIdentity,
  currentPath,
  currentOutlet,
  tabs,
}: {
  workspace: RefObject<HTMLDivElement | null>;
  currentIdentity: string;
  currentPath: string;
  currentOutlet: ReactNode;
  tabs: readonly AppTab[];
}) {
  const navigate = useNavigate();
  const [slot, setSlot] = useState<HTMLDivElement | null>(null);
  const [pinned, setPinned] = useState<Outlet | null>(null);
  const [audio, setAudioState] = useState<ReadonlyMap<string, AudioChoice>>(() => new Map());
  const setAudio = useCallback((id: string, muted: boolean, override: boolean) => {
    setAudioState((old) => {
      const previous = old.get(id);
      if (previous?.muted === muted && previous.override === override) return old;
      return new Map(old).set(id, { muted, override });
    });
  }, []);
  const release = useCallback((id: string) => {
    setPinned((owner) => (owner?.identity === id ? null : owner));
  }, []);

  function capture(picture: HTMLVideoElement | null, background: boolean) {
    const active = workspace.current?.querySelector<HTMLElement>('[data-pip-outlet="active"]');
    if (!active || (picture && !active.contains(picture))) return;
    if (pinned?.picture && pinned.picture !== picture) exitPicture(pinned.picture);
    const width = active.getBoundingClientRect().width;
    setPinned({
      identity: currentIdentity,
      path: currentPath,
      node: currentOutlet,
      width: width > 0 ? width : null,
      picture,
      background,
    });
  }
  function allow(id: string, enable: boolean) {
    if (id !== currentIdentity) return;
    if (pinned?.identity === id && pinned.picture) {
      setPinned({ ...pinned, background: enable });
    } else if (enable) capture(null, true);
    else release(id);
  }

  const enter = useEffectEvent((video: HTMLVideoElement) => {
    capture(video, pinned?.identity === currentIdentity && pinned.background);
  });
  const finishPicture = useEffectEvent((video: HTMLVideoElement, intentional: boolean) => {
    if (pinned?.picture !== video) return;
    if (
      !intentional &&
      !video.paused &&
      !video.ended &&
      video.isConnected &&
      !document.pictureInPictureElement &&
      pinned.identity !== currentIdentity
    ) {
      // 等原标签真正激活再移除保留项，避免导航中途重建播放器。
      setPinned({ ...pinned, picture: null });
      void navigate(pinned.path);
    } else {
      setPinned(pinned.background ? { ...pinned, picture: null } : null);
    }
  });
  useLayoutEffect(() => {
    const root = workspace.current;
    if (!root) return;
    const timers = new Set<number>();
    function start(e: Event) {
      if (e.target instanceof HTMLVideoElement) enter(e.target);
    }
    function leave(e: Event) {
      const video = e.target;
      if (!(video instanceof HTMLVideoElement)) return;
      const intentional = takeIntentionalPictureInPictureExit(video);
      const timer = window.setTimeout(() => {
        timers.delete(timer);
        finishPicture(video, intentional);
      }, 0);
      timers.add(timer);
    }
    root.addEventListener("enterpictureinpicture", start, true);
    root.addEventListener("leavepictureinpicture", leave, true);
    root.addEventListener("playing", onSound, true);
    root.addEventListener("volumechange", onSound, true);
    return () => {
      timers.forEach((timer) => window.clearTimeout(timer));
      root.removeEventListener("enterpictureinpicture", start, true);
      root.removeEventListener("leavepictureinpicture", leave, true);
      root.removeEventListener("playing", onSound, true);
      root.removeEventListener("volumechange", onSound, true);
    };
  }, [workspace]);

  useLayoutEffect(() => {
    const picture = pinned?.picture;
    return () => {
      if (picture && !picture.isConnected) exitPicture(picture);
    };
  }, [pinned?.picture]);
  useLayoutEffect(() => {
    if (!pinned) return;
    if (!tabs.some((tab) => tabIdentity(tab.path) === pinned.identity)) {
      exitPicture(pinned.picture);
      setPinned(null);
    } else if (!pinned.picture && !pinned.background && currentIdentity === pinned.identity) {
      setPinned(null);
    }
  }, [tabs, pinned, currentIdentity]);
  useEffect(() => {
    const ids = new Set(tabs.map((t) => tabIdentity(t.path)));
    setAudioState((old) => {
      if ([...old.keys()].every((id) => ids.has(id) || id === currentIdentity)) return old;
      return new Map([...old].filter(([id]) => ids.has(id) || id === currentIdentity));
    });
  }, [tabs, currentIdentity]);
  const controls: Controls = {
    current: currentIdentity,
    pinned,
    allow,
    audio,
    setAudio,
    release,
    detachPicture(video) {
      setPinned((owner) => {
        if (owner?.picture !== video) return owner;
        return owner.background ? { ...owner, picture: null } : null;
      });
    },
    slot,
  };
  return { pinned, controls, bar: <div className="shrink-0" ref={setSlot} /> };
}

// 后台播放和画中画会保留整页。挂到 body 的弹窗不受离屏容器的 inert 约束。
export function useBackgroundPlaybackPage() {
  const id = useTabIdentity();
  const controls = useContext(WorkspacePlaybackContext);
  return !!id && controls?.pinned?.identity === id && controls.current !== id;
}

export function useTabAudio(path: string) {
  const context = useContext(WorkspacePlaybackContext);
  const id = tabIdentity(path);
  if (!context || !/^\/live\/[^/]+$/.test(id)) return null;
  const muted = context.audio.get(id)?.muted ?? false;
  return { muted, toggle: () => context.setAudio(id, !muted, true) };
}

export function usePlayerWorkspace({
  localMuted,
  available,
  title,
  playing,
  toggle,
}: {
  localMuted: boolean;
  available: boolean;
  title: string;
  playing: boolean;
  toggle: () => void;
}) {
  const id = useTabIdentity();
  const controls = useContext(WorkspacePlaybackContext);
  const setAudio = controls?.setAudio;
  const release = controls?.release;
  const choice = id ? controls?.audio.get(id) : undefined;
  const muted = choice?.override ? choice.muted : localMuted;
  useLayoutEffect(() => {
    if (id && setAudio && !choice?.override) setAudio(id, localMuted, false);
  }, [choice?.override, id, localMuted, setAudio]);
  useLayoutEffect(() => {
    if (!id || !release) return;
    if (!available) release(id);
    return () => release(id);
  }, [id, available, release]);
  const owner = controls?.pinned?.identity === id ? controls.pinned : null;
  // 换片时旧节点可能先脱离 DOM，工作区收不到它的退出事件。
  // 只保留用户明确允许的后台播放，避免下一片无入口地继续发声。
  useLayoutEffect(() => {
    if (owner?.picture && !owner.picture.isConnected) controls?.detachPicture(owner.picture);
  });
  const enabled = !!owner?.background;
  const active = !!id && controls?.current === id;
  const audio = useTabAudio(id ?? "");
  const background =
    owner && !active && enabled && !owner.picture && controls?.slot
      ? createPortal(
          <PlaybackBar
            audio={audio}
            title={title}
            path={owner.path}
            playing={playing}
            toggle={toggle}
            stop={() => controls.release(owner.identity)}
          />,
          controls.slot,
        )
      : null;
  return {
    muted,
    enabled,
    background,
    toggleBackground: active && available ? () => controls.allow(id, !enabled) : null,
    choose: (next: boolean) => {
      if (id && setAudio) setAudio(id, next, false);
    },
  };
}
