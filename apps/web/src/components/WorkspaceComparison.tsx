import { Columns2, GripVertical, X } from "lucide-react";
import { lazy, Suspense, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { Route, Routes } from "react-router-dom";
import { minPanel, handleWidth, type Comparison } from "./useComparison";
import { tabIdentity, useLayoutStore } from "../stores/layoutStore";
import { TabIdentityContext } from "../stores/tabState";
import { restoreWorkspaceScroll } from "./workspaceScroll";
import { PageLoading } from "./Loading";
import { Button } from "./ui/button";

const TaskPage = lazy(() =>
  import("../pages/TasksPage").then((module) => ({ default: module.TasksPage })),
);
export function WorkspaceComparison({
  pair,
  width,
  copies,
  onExit,
}: {
  pair: Comparison;
  width: number;
  copies: RefObject<Map<string, number>>;
  onExit: () => void;
}) {
  const { left, path } = pair;
  const identity = tabIdentity(path);
  const duplicate = left === identity;
  const [percent, setPercent] = useState(50);
  const min = Math.ceil((100 * minPanel) / (width - handleWidth));
  const clamp = (n: number) => Math.min(100 - min, Math.max(min, n));
  const split = clamp(percent);
  const drag = useRef<{ id: number; x: number; start: number; span: number } | null>(null);
  function dragTo(event: React.PointerEvent<HTMLDivElement>) {
    const from = drag.current;
    if (!from || from.id !== event.pointerId) return;
    setPercent(clamp(Math.round(from.start + (100 * (event.clientX - from.x)) / from.span)));
  }
  function endDrag(event: React.PointerEvent<HTMLDivElement>) {
    if (drag.current?.id !== event.pointerId) return;
    // 快速松手时浏览器可能合并移动事件。取消和意外失去捕获不使用终止坐标。
    if (event.type === "pointerup") dragTo(event);
    drag.current = null;
  }
  const body = useRef<HTMLDivElement>(null);
  const exit = useRef<HTMLButtonElement>(null);
  const divider = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const splitHandle = divider.current;
    const comparison = panel.current;
    return () => {
      const focus = document.activeElement;
      if (focus && (focus === splitHandle || comparison?.contains(focus))) {
        document.getElementById("app-workspace")?.focus({ preventScroll: true });
      }
    };
  }, []);
  useLayoutEffect(() => {
    const el = body.current;
    if (!el) return;
    exit.current?.focus({ preventScroll: true });
    const positions = copies.current;
    const saved = duplicate
      ? positions.get(identity)
      : useLayoutStore.getState().viewStates[identity]?.scrollTop;
    const target =
      saved ?? (duplicate ? document.getElementById("app-workspace")?.scrollTop : 0) ?? 0;
    const restoration = restoreWorkspaceScroll(el, target);
    return () => {
      const top = restoration.position();
      restoration.stop();
      const state = useLayoutStore.getState();
      if (!state.tabs.some((tab) => tabIdentity(tab.path) === identity)) return;
      if (duplicate) positions.set(identity, top);
      else state.setTabScroll(identity, top);
    };
  }, [copies, duplicate, identity]);
  return (
    <>
      <div
        ref={divider}
        role="separator"
        aria-label="调整对照列宽"
        aria-orientation="vertical"
        tabIndex={0}
        aria-valuemin={min}
        aria-valuemax={100 - min}
        aria-valuenow={split}
        aria-valuetext={"左侧 " + String(split) + "%"}
        title="拖动或按左右方向键调整，双击恢复等宽"
        className="group flex shrink-0 cursor-col-resize touch-none items-center justify-center border-x border-border bg-surface-muted text-muted hover:text-accent focus-visible:text-accent"
        style={{ width: handleWidth }}
        onPointerDown={(e) => {
          if (e.button !== 0 || drag.current || width <= handleWidth) return;
          e.currentTarget.setPointerCapture(e.pointerId);
          drag.current = { id: e.pointerId, x: e.clientX, start: split, span: width - handleWidth };
        }}
        onPointerMove={dragTo}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onLostPointerCapture={endDrag}
        onDoubleClick={() => setPercent(50)}
        onKeyDown={(e) => {
          const next = (
            {
              ArrowLeft: split - 5,
              ArrowRight: split + 5,
              Home: min,
              End: 100 - min,
              Enter: 50,
            } as Record<string, number>
          )[e.key];
          if (typeof next === "number") {
            e.preventDefault();
            setPercent(clamp(next));
          }
        }}
      >
        <GripVertical aria-hidden className="size-4" />
      </div>
      <section
        ref={panel}
        aria-label="对照视图"
        style={{ width: ((width - handleWidth) * (100 - split)) / 100 }}
        className="flex min-w-0 shrink-0 flex-col bg-canvas"
      >
        <div className="flex items-center gap-2 border-b border-border bg-surface px-3 py-1 text-xs">
          <Columns2 aria-hidden className="size-4 text-accent" />
          <span className="flex-1 text-secondary">
            {duplicate ? "同一任务 · 独立视图" : "任务对照"}
          </span>
          <Button ref={exit} size="compact" variant="ghost" onClick={onExit}>
            <X aria-hidden />
            退出对照
          </Button>
        </div>
        <div
          ref={body}
          data-workspace-scroll=""
          tabIndex={0}
          role="region"
          aria-label="对照内容"
          className="@container/workspace app-scrollbar min-h-0 flex-1 overflow-auto"
        >
          <div className="p-4">
            <TabIdentityContext value={null}>
              <Suspense fallback={<PageLoading />}>
                <Routes location={path}>
                  <Route path="/tasks/:taskId" element={<TaskPage />} />
                </Routes>
              </Suspense>
            </TabIdentityContext>
          </div>
        </div>
      </section>
    </>
  );
}
