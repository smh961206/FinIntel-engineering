// 工具栏换行、播放器缩放时，后续吸顶元素始终贴着其下沿。
function measureOffset(property: string) {
  return (element: HTMLElement | null) => {
    const parent = element?.parentElement;
    if (!element || !parent || typeof ResizeObserver === "undefined") return;
    const update = () =>
      parent.style.setProperty(property, `${element.getBoundingClientRect().height}px`);
    update();
    const observer = new ResizeObserver(update);
    observer.observe(element, { box: "border-box" });
    return () => {
      observer.disconnect();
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
