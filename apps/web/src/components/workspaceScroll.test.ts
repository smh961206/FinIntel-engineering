import { afterEach, expect, it, vi } from "vitest";
import { restoreWorkspaceScroll } from "./workspaceScroll";

afterEach(() => vi.unstubAllGlobals());

function delayedContent() {
  const node = document.createElement("div");
  node.append(document.createElement("div"));
  let top = 0;
  let height = 0;
  let resize: () => void;
  const disconnect = vi.fn();
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(callback: () => void) {
        resize = callback;
      }
      observe = vi.fn();
      disconnect = disconnect;
    },
  );
  Object.defineProperty(node, "scrollTop", {
    get: () => top,
    set: (value: number) => {
      top = Math.min(value, height);
    },
  });
  return {
    node,
    disconnect,
    grow: (space: number) => {
      height = space;
      resize();
    },
  };
}

it("骨架和分批加载期间不丢失阅读位置，正文加载后仅恢复一次", () => {
  const { node, grow, disconnect } = delayedContent();
  const view = restoreWorkspaceScroll(node, 625);
  expect(node.scrollTop).toBe(0);
  grow(100);
  expect(node.scrollTop).toBe(100);
  expect(view.position()).toBe(625);
  grow(800);
  expect(node.scrollTop).toBe(625);
  expect(disconnect).toHaveBeenCalledOnce();
  node.scrollTop = 305;
  grow(900);
  expect(view.position()).toBe(305);
});

it.each(["pointerdown", "touchstart", "wheel", "keydown"])("用户 %s 后迟到内容不抢滚动", (type) => {
  const { node, grow } = delayedContent();
  let saved = 625;
  const view = restoreWorkspaceScroll(node, saved, () => {
    saved = view.position();
  });
  grow(300);
  node.firstElementChild?.dispatchEvent(new Event(type, { bubbles: true }));
  grow(800);
  expect(saved).toBe(300);
  expect(node.scrollTop).toBe(300);
  expect(view.position()).toBe(300);
});

it("定位到来源或离开后，原观察器不再改变位置", () => {
  const { node, grow } = delayedContent();
  const view = restoreWorkspaceScroll(node, 625);
  grow(300);
  node.scrollTop = 80;
  grow(800);
  expect(view.position()).toBe(80);
  const next = restoreWorkspaceScroll(node, 960);
  next.stop();
  grow(1100);
  expect(node.scrollTop).toBe(800);
});
