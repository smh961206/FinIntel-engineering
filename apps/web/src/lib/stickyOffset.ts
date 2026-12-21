// 工具栏换行、播放器缩放时，后续吸顶元素始终贴着其下沿。
function measureOffset(property: string) {
  return (element: HTMLDivElement | null) => {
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

export const measureToolbar = measureOffset("--toolbar-height");
export const measurePlayer = measureOffset("--player-height");
