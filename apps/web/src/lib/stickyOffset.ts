// 工具栏换行、播放器缩放时，后续吸顶元素始终贴着其下沿。
function measureOffset(property: string) {
  return (element: HTMLElement | null) => {
    const parent = element?.parentElement;
    if (!element || !parent || typeof ResizeObserver === "undefined") return;
    const toolbar = element.matches(".list-toolbar, .editor-toolbar, .prompt-toolbar");
    const player = property === "--player-height";
    const workspace =
      toolbar || player ? element.closest<HTMLElement>("[data-workspace-scroll]") : null;
    const update = () => {
      const height = element.getBoundingClientRect().height;
      // 低高度或放大后筛选区可能占满一屏。让过高的区域随页滚动，表头同步贴顶。
      const unpin = toolbar && !!workspace?.clientHeight && height > workspace.clientHeight * 0.4;
      if (player && workspace?.clientHeight && workspace.firstElementChild) {
        // 用实际滚动区扣除底部留白和媒体与正文之间的间距，兼容触控底栏、键盘和缩放。
        const bottom = parseFloat(getComputedStyle(workspace.firstElementChild).paddingBottom) || 0;
        const gap = parseFloat(getComputedStyle(parent).rowGap) || 0;
        parent.style.setProperty(
          "--reading-space",
          `${Math.max(0, workspace.clientHeight - bottom - gap)}px`,
        );
      }
      if (toolbar) element.toggleAttribute("data-flowing", unpin);
      parent.style.setProperty(property, `${unpin ? 0 : height}px`);
    };
    update();
    const observer = new ResizeObserver(update);
    observer.observe(element, { box: "border-box" });
    if (workspace) observer.observe(workspace);
    return () => {
      observer.disconnect();
      if (toolbar) element.removeAttribute("data-flowing");
      if (player) parent.style.removeProperty("--reading-space");
      parent.style.removeProperty(property);
    };
  };
}

export const measureEditor = measureOffset("--editor-height");
export const measureToolbar = measureOffset("--toolbar-height");
export const measurePlayer = measureOffset("--player-height");

export const measureDraft = measureOffset("--draft-height");

// 标题换行过多时优先保留阅读空间。仅在尺寸变化时测量，不监听滚动。
export function measureDetail(header: HTMLElement | null) {
  const page = header?.parentElement;
  const workspace = page?.closest<HTMLElement>("[data-workspace-scroll]");
  if (!header || !page || !workspace || typeof ResizeObserver === "undefined") return;
  const update = () => {
    const height = header.getBoundingClientRect().height;
    const fits = window.innerHeight >= 620 && height <= workspace.clientHeight / 4;
    header.toggleAttribute("data-pinned", fits);
    page.style.setProperty("--detail-height", fits ? `${height}px` : "0px");
  };
  const observer = new ResizeObserver(update);
  observer.observe(header, { box: "border-box" });
  observer.observe(workspace);
  update();
  return () => {
    observer.disconnect();
    page.style.removeProperty("--detail-height");
  };
}
