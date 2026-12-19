import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { RealtimeStatus } from "./RealtimeStatus";

it("短暂重连保持轻量状态，连续异常只在底栏提示，点击才打开详情，恢复后重新计时", () => {
  vi.useFakeTimers();
  try {
    const view = render(<RealtimeStatus status="reconnecting" lastEventAt={null} />);
    expect(screen.getByRole("status")).toHaveTextContent("重连中");
    act(() => {
      vi.advanceTimersByTime(4000);
    });
    view.rerender(<RealtimeStatus status="connecting" lastEventAt="2026-12-14T00:00:00Z" />);
    act(() => {
      vi.advanceTimersByTime(3999);
    });
    expect(screen.queryByRole("button", { name: "更新暂缓" })).toBeNull();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    const trigger = screen.getByRole("button", { name: "更新暂缓" });
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(trigger);
    expect(screen.getByRole("dialog", { name: "实时更新说明" })).toHaveTextContent(
      "直播和录制状态可能有延迟",
    );
    expect(screen.getByRole("dialog")).toHaveTextContent("2026/12/14 08:00:00");
    expect(screen.getByRole("dialog")).not.toHaveTextContent("北京时间");
    view.rerender(<RealtimeStatus status="connected" lastEventAt={null} />);
    expect(screen.getByRole("status")).toHaveTextContent("实时已连接");
    expect(screen.queryByRole("dialog")).toBeNull();
    view.rerender(<RealtimeStatus status="reconnecting" lastEventAt={null} />);
    expect(screen.getByRole("status")).toHaveTextContent("重连中");
  } finally {
    vi.useRealTimers();
  }
});
