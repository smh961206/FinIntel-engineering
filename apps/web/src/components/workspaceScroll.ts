// 内容可能先显示骨架。等待正文撑开时保留目标位置，用户开始操作后不再拉回。
export function restoreWorkspaceScroll(
  node: HTMLElement,
  target: number,
  interrupted?: () => void,
) {
  const events = ["keydown", "pointerdown", "wheel", "touchstart"];
  let observer: ResizeObserver | undefined;
  let applied = 0;
  const stop = () => {
    observer?.disconnect();
    observer = undefined;
    for (const name of events) node.removeEventListener(name, cancel, true);
  };
  const cancel = () => {
    stop();
    interrupted?.();
  };
  const restore = () => {
    node.scrollTop = target;
    applied = node.scrollTop;
    if (applied >= target - 1) stop();
  };
  restore();
  if (applied < target - 1 && node.firstElementChild && typeof ResizeObserver !== "undefined") {
    for (const name of events) node.addEventListener(name, cancel, true);
    observer = new ResizeObserver(() => {
      if (!observer) return;
      if (node.scrollTop !== applied) stop();
      else restore();
    });
    observer.observe(node.firstElementChild);
    observer.observe(node);
  }
  return {
    position() {
      // 来源定位或主动滚动已经接管时，采用新位置。
      if (node.scrollTop !== applied) stop();
      return observer ? target : node.scrollTop;
    },
    stop,
  };
}
