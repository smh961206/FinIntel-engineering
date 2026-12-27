import { afterEach, expect, it, vi } from "vitest";

import { measureDraft, measureEditor, measurePlayer, measureToolbar } from "./stickyOffset";

afterEach(() => {
  vi.unstubAllGlobals();
});

it("同一容器内的吸顶区域分别按实际高度更新，换行和卸载不影响相邻区域", () => {
  const updates = new Map<Element, () => void>();
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(private update: () => void) {}
      observe(element: Element) {
        updates.set(element, this.update);
      }
      disconnect() {
        for (const [element, update] of updates)
          if (update === this.update) updates.delete(element);
      }
    },
  );
  const parent = document.createElement("section");
  const regions = [
    [measureEditor, "--editor-height"],
    [measureToolbar, "--toolbar-height"],
    [measurePlayer, "--player-height"],
    [measureDraft, "--draft-height"],
  ] as const;
  const mounted = regions.map(([measure, variable], index) => {
    const element = document.createElement("div");
    parent.append(element);
    const height = 40 + index;
    const rect = vi
      .spyOn(element, "getBoundingClientRect")
      .mockReturnValue(new DOMRect(0, 0, 300, height));
    const cleanup = measure(element);
    expect(parent.style.getPropertyValue(variable)).toBe(`${height}px`);
    return { element, variable, rect, cleanup };
  });
  for (const { element, variable, rect } of mounted) {
    rect.mockReturnValue(new DOMRect(0, 0, 150, 89.5));
    updates.get(element)?.();
    expect(parent.style.getPropertyValue(variable)).toBe("89.5px");
  }
  for (const { variable, cleanup } of mounted) {
    expect(parent.style.getPropertyValue(variable)).toBe("89.5px");
    cleanup?.();
    expect(parent.style.getPropertyValue(variable)).toBe("");
  }
  expect(updates.size).toBe(0);
});

it.each(["list-toolbar", "editor-toolbar", "prompt-toolbar"])(
  "%s 按工作区高度决定是否固定，解除固定后表头不留白",
  (name) => {
    let update = () => {};
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(callback: () => void) {
          update = callback;
        }
        observe() {}
        disconnect() {}
      },
    );
    const ws = document.createElement("div");
    ws.setAttribute("data-workspace-scroll", "");
    const panel = document.createElement("section");
    const bar = document.createElement("div");
    bar.className = name;
    ws.append(panel);
    panel.append(bar);
    let height = 500;
    Object.defineProperty(ws, "clientHeight", { get: () => height });
    vi.spyOn(bar, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 290, 210));
    const cleanup = measureToolbar(bar);
    expect(bar).toHaveAttribute("data-flowing");
    expect(panel.style.getPropertyValue("--toolbar-height")).toBe("0px");
    height = 800;
    update();
    expect(bar).not.toHaveAttribute("data-flowing");
    expect(panel.style.getPropertyValue("--toolbar-height")).toBe("210px");
    height = 400;
    update();
    cleanup?.();
    expect(bar).not.toHaveAttribute("data-flowing");
  },
);
