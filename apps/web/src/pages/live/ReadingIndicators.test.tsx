import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { first, render, session, timeline } from "../../test/liveWorkbench";
import { LiveWorkbench } from "./LiveWorkbench";
import { SessionRecordRow } from "./SessionInfo";
import { panelStatus } from "./readingStatus";

const stage: ApiSchemas["LiveStageHealth"] = {
  kind: "live_segment.correct",
  stage: "逐字稿校对",
  pending: 0,
  running: 1,
  failures: 0,
  unrecovered_failures: 0,
  reconciling: 0,
  retries: 0,
  last_at: session.detected_at,
  last_error: null,
  last_task_id: "task",
  state: "RUNNING",
  issues: [],
};

it("列表只显示直播与录制状态，分项、延迟和旧接口 AI 提示均不进入整行链接", () => {
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <SessionRecordRow
        session={{
          ...session,
          lag_ms: 92000,
          reading_stages: [
            { kind: "live_segment.asr", state: "RUNNING" },
            { kind: "live_segment.correct", state: "FAILED" },
            { kind: "live.topics", state: "RECOVERED" },
          ],
        }}
      />
    </QueryClientProvider>,
  );
  const row = screen.getByRole("link");
  expect(row).not.toHaveAccessibleName(/逐字稿|时间轴|总结|AI/);
  expect(row).not.toHaveTextContent(/逐字稿|时间轴|总结|AI|延迟/);
  expect(row).toHaveAttribute("href", "/live/session");
  expect(screen.queryByRole("button")).toBeNull();
  view.rerender(
    <QueryClientProvider client={client}>
      <SessionRecordRow session={session} />
    </QueryClientProvider>,
  );
  expect(row).not.toHaveTextContent("AI 处理中");
});

it("成功分章不证明整场已交付，单有转写也不代表已经校对", () => {
  const item: ApiSchemas["LiveSession"] = {
    ...session,
    reading_stages: [
      { kind: "live_segment.asr", state: "SUCCESS" },
      { kind: "live.summary", state: "SUCCESS" },
    ],
  };
  const input = { readable: false, failed: false, loading: false };
  expect(panelStatus(item, "总结", input).tone).not.toBe("success");
  expect(panelStatus(item, "逐字稿", { ...input, incomplete: true }).label).toBe("待校对");
  expect(
    panelStatus(
      { ...item, reading_stages: [{ kind: "live.summary", state: "SUCCESS", has_report: true }] },
      "总结",
      input,
    ).tone,
  ).not.toBe("success");
});

it("已有正文时只在页签显示任务状态，键盘切换后仍可搜索，读取失败单独提示", () => {
  const view = render(
    <LiveWorkbench
      session={{
        ...session,
        stage_health: [
          stage,
          { ...stage, kind: "live.topics", running: 0, pending: 1, state: "PENDING" },
        ],
      }}
      segments={[first]}
      timeline={timeline}
    />,
  );
  const text = screen.getByRole("button", { name: "逐字稿", pressed: true });
  expect(text).toHaveAttribute("aria-description", "处理中");
  expect(screen.getByText(first.text)).toBeVisible();
  expect(text).toHaveAttribute("title", "正在校对文字");
  expect(screen.queryByText("正在更新，可继续阅读现有内容")).toBeNull();
  expect(screen.queryByRole("link", { name: "查看任务" })).toBeNull();
  expect(screen.getByRole("searchbox", { name: "搜索整场逐字稿" })).toBeVisible();
  fireEvent.keyDown(text, { key: "Home" });
  const topics = screen.getByRole("button", { name: "时间轴", pressed: true });
  expect(topics).toHaveAttribute("aria-description", "等待处理");
  expect(topics.querySelectorAll("svg")).toHaveLength(1);
  expect(topics.querySelector("svg")).toHaveClass("lucide-clock-3");
  expect(topics.querySelector('[class*="animate-spin"]')).toBeNull();
  expect(topics).toHaveAttribute("title", "等待整理主题");
  expect(screen.queryByText("等待整理主题")).toBeNull();
  expect(screen.queryByRole("link", { name: "查看任务" })).toBeNull();
  expect(screen.getByRole("searchbox", { name: "搜索整场时间轴" })).toBeVisible();
  view.rerender(
    <LiveWorkbench
      session={session}
      failures={{ timeline: "请重试" }}
      segments={[first]}
      timeline={timeline}
    />,
  );
  expect(topics).toHaveAttribute("aria-description", "读取失败");
  expect(screen.getByText("请重试")).toBeVisible();
  expect(screen.queryByRole("link", { name: "查看任务" })).toBeNull();
});

it("同一阶段待对账和失败优先于活动，恢复后仍可核查历史", () => {
  const workbench = (changes: Partial<typeof stage>) => (
    <LiveWorkbench
      session={{ ...session, stage_health: [{ ...stage, failures: 1, ...changes }] }}
      segments={[first]}
      timeline={timeline}
    />
  );
  const view = render(workbench({ reconciling: 1, unrecovered_failures: 1 }));
  const tab = screen.getByRole("button", { name: "逐字稿" });
  expect(tab).toHaveAttribute("aria-description", "待对账");
  view.rerender(workbench({ unrecovered_failures: 1 }));
  expect(tab).toHaveAttribute("aria-description", "失败");
  view.rerender(workbench({ state: "SUCCESS", running: 0 }));
  expect(tab).toHaveAttribute("aria-description", "已恢复");
  expect(tab).toHaveTextContent(/^逐字稿$/);
  expect(tab.querySelectorAll("svg")).toHaveLength(1);
  expect(tab.querySelector("svg")).toHaveClass("lucide-audio-lines");
  expect(screen.queryByRole("link", { name: "查看任务" })).toBeNull();
});

it("转写任务成功但没有可读正文时，空态和页签都不显示完成", () => {
  render(
    <LiveWorkbench
      session={{
        ...session,
        stage_health: [{ ...stage, kind: "live_segment.asr", running: 0, state: "SUCCESS" }],
      }}
      segments={[]}
      timeline={null}
    />,
  );
  expect(screen.getByRole("button", { name: "逐字稿" })).toHaveAttribute(
    "aria-description",
    "暂无",
  );
  expect(screen.getByText("暂无逐字稿")).toBeVisible();
  const transcript = screen
    .getByText("暂无逐字稿")
    .parentElement?.querySelector('[data-reading-placeholder="逐字稿"]');
  expect(transcript).toHaveClass("text-muted/65");
  expect(transcript).toHaveAttribute("aria-hidden", "true");
  expect(transcript?.querySelector("svg path[stroke-width='4']")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "时间轴" }));
  const topics = screen
    .getByRole("region", { name: "主题时间轴" })
    .querySelector('[data-reading-placeholder="时间轴"]');
  expect(topics).toHaveClass("text-muted/65");
  expect(topics).toHaveAttribute("aria-hidden", "true");
  expect(topics?.querySelector("svg circle")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "逐字稿" }));
  expect(screen.queryByText("已完成")).toBeNull();
  expect(screen.getByRole("link", { name: "查看任务" })).toBeVisible();
});

it.each([true, false])("已结束场次列表不展示 AI 提示或悬浮层，报告标记 %s", (has_report) => {
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } });
  render(
    <QueryClientProvider client={client}>
      <SessionRecordRow
        session={{
          ...session,
          session_state: "CLOSED",
          platform_state: "OFFLINE",
          ended_at: session.detected_at,
          recording_state: "STOPPED",
          reading_stages: [
            { kind: "live_segment.correct", state: "SUCCESS" },
            { kind: "live.topics", state: "RECOVERED" },
            { kind: "live.summary", state: "RECOVERED", has_report },
          ],
        }}
      />
    </QueryClientProvider>,
  );
  const row = screen.getByRole("link");
  expect(row).toHaveTextContent("已结束");
  expect(row).not.toHaveTextContent(/总结|时间轴|逐字稿|已恢复/);
  expect(row.querySelector(".lucide-sparkles")).toBeNull();
  fireEvent.pointerEnter(row, { pointerType: "mouse" });
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("逐字稿和时间轴只在页签显示任务图标，正文只写一次具体阶段，任务链接随页签变化", () => {
  render(
    <LiveWorkbench
      session={{
        ...session,
        stage_health: [
          stage,
          { ...stage, kind: "live.topics", state: "PENDING", running: 0, pending: 1 },
        ],
      }}
      segments={[]}
      timeline={null}
    />,
  );
  const transcript = screen.getByRole("button", { name: "逐字稿", pressed: true });
  expect(transcript.querySelectorAll('[class*="animate-spin"]')).toHaveLength(1);
  for (const [name, title, kind, shape] of [
    ["逐字稿", "正在校对文字", "live_segment.correct", "path[stroke-width='4']"],
    ["时间轴", "等待整理主题", "live.topics", "circle"],
  ] as const) {
    if (name === "时间轴") fireEvent.keyDown(transcript, { key: "Home" });
    const panel = screen.getByRole("region", { name: name === "逐字稿" ? name : "主题时间轴" });
    expect(panel).not.toHaveClass("hidden");
    const heading = within(panel).getByRole("heading", { name: title });
    const status = heading.closest('[role="status"]');
    expect(status?.textContent).toBe(title);
    expect(status?.querySelectorAll("svg")).toHaveLength(1);
    expect(status?.querySelector("[data-reading-placeholder]")).toHaveAttribute(
      "data-reading-placeholder",
      name,
    );
    expect(status?.querySelector("svg")?.querySelector(shape)).toBeTruthy();
    expect(status?.querySelector("[data-reading-placeholder]")).toHaveClass("text-muted/65");
    expect(heading).toHaveClass("text-ink");
    expect(status?.querySelector('[class*="animate-spin"]')).toBeNull();
    const link = within(panel).getByRole("link", { name: "查看任务" });
    expect(link).toHaveAttribute("href", "/tasks?live_session_id=session&kind=" + kind);
    expect(link).toHaveClass("bg-transparent", "text-accent");
  }
});

it.each([
  ["PENDING", "等待处理", "等待校对文字"],
  ["RUNNING", "处理中", "正在校对文字"],
  ["FAILED", "失败", "逐字稿校对失败"],
] as const)("首段只有原稿时按校对任务 %s 展示，首段可读后切回正文", (state, label, title) => {
  const health = {
    ...stage,
    state,
    pending: Number(state === "PENDING"),
    running: Number(state === "RUNNING"),
    failures: Number(state === "FAILED"),
    unrecovered_failures: Number(state === "FAILED"),
  };
  const pending = { ...first, corrected_version_id: null, text: "尚未校对的原稿" };
  const view = render(
    <LiveWorkbench
      session={{ ...session, stage_health: [health] }}
      segments={[pending]}
      timeline={null}
    />,
  );
  const tab = screen.getByRole("button", { name: "逐字稿", pressed: true });
  const panel = screen.getByRole("region", { name: "逐字稿" });
  expect(tab).toHaveAttribute("aria-description", label);
  expect(within(panel).getByRole("heading", { name: title })).toBeVisible();
  expect(panel.querySelectorAll("[data-reading-placeholder]")).toHaveLength(1);
  const color =
    state === "FAILED" ? "text-danger" : state === "PENDING" ? "text-warning" : "text-accent";
  expect(tab.querySelector("svg")).toHaveClass(color);
  expect(panel.querySelector("[data-reading-placeholder]")).toHaveClass("text-muted/65");
  expect(within(panel).getByRole("heading")).toHaveClass("text-ink");
  expect(panel).not.toHaveTextContent(/暂无校对稿|尚未校对的原稿|仅显示已校对的内容/);
  expect(within(panel).getByRole("link", { name: "查看任务" })).toHaveAttribute(
    "href",
    "/tasks?live_session_id=session&kind=live_segment.correct",
  );
  expect(within(panel).queryByRole("searchbox")).toBeNull();
  view.rerender(<LiveWorkbench session={session} segments={[first]} timeline={null} />);
  expect(tab).toHaveAttribute("aria-description", "可阅读");
  expect(within(panel).getByText(first.text)).toBeVisible();
  expect(panel.querySelector("[data-reading-placeholder]")).toBeNull();
  expect(within(panel).queryByRole("link", { name: "查看任务" })).toBeNull();
});

it.each([
  ["live.topics", "时间轴", "时间轴生成失败"],
  ["live_segment.asr", "逐字稿", "音频转写失败"],
  ["live_segment.correct", "逐字稿", "逐字稿校对失败"],
  ["transcript.reading_layout", "逐字稿", "逐字稿分段失败"],
  ["live.summary", "总结", "总结生成失败"],
] as const)("%s 失败只在页签标红，正文用浅灰插图和本场任务文字链接", (kind, panel, title) => {
  render(
    <LiveWorkbench
      session={{
        ...session,
        ended_at: session.detected_at,
        platform_state: "OFFLINE",
        session_state: "CLOSED",
        stage_health: [
          { ...stage, kind, state: "FAILED", running: 0, failures: 1, unrecovered_failures: 1 },
        ],
      }}
      segments={[]}
      timeline={null}
    />,
  );
  const tab = screen.getByRole("button", { name: panel });
  fireEvent.click(tab);
  expect(tab.querySelector("svg")).toHaveClass("lucide-circle-x", "text-danger");
  const heading = screen.getByRole("heading", { name: title });
  expect(heading).toHaveClass("text-ink");
  const alert = heading.closest('[role="alert"]');
  expect(alert?.querySelector("[data-reading-placeholder]")).toHaveClass("text-muted/65");
  const link = screen.getByRole("link", { name: "查看任务" });
  expect(link).toHaveClass("text-accent");
  expect(link.querySelector("svg")).toBeNull();
  expect(link).toHaveAttribute("href", "/tasks?live_session_id=session&kind=" + kind);
});
