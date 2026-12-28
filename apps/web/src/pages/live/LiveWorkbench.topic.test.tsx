import { fireEvent, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { first, render, session, timeline } from "../../test/liveWorkbench";
import { LiveWorkbench } from "./LiveWorkbench";

it.each([[[]], [[first.anchor_id]], [["later", first.anchor_id]]])(
  "有无引用都只读时间轴，不导航或追读逐字稿 %j",
  (anchors) => {
    const load = vi.fn();
    render(
      <LiveWorkbench
        session={session}
        segments={[first]}
        openPanel="时间轴"
        hasMore
        pagination={{ cursor: "next", count: 1, busy: false, failed: false, load }}
        timeline={{
          ...timeline,
          entries: timeline.entries.map((entry) => ({ ...entry, anchor_ids: anchors })),
        }}
      />,
    );
    const region = screen.getByRole("region", { name: "主题时间轴" });
    expect(region).not.toHaveTextContent(/逐字稿|自由阅读/);
    fireEvent.click(within(region).getByText("板块观察"));
    expect(screen.getByRole("button", { name: "时间轴" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByLabelText("逐字稿分片").closest("section")).toHaveClass("hidden");
    expect(load).not.toHaveBeenCalled();
  },
);
