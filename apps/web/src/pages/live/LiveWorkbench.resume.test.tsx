import { fireEvent, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useLayoutStore } from "../../stores/layoutStore";
import { TabIdentityContext } from "../../stores/tabState";
import { first, last, render, session, timeline } from "../../test/liveWorkbench";
import { LiveWorkbench } from "./LiveWorkbench";
import { transcriptAnchorKey } from "./useTranscriptResume";

const id = (i: number) => "00000000-0000-4000-8000-" + String(i).padStart(12, "0");
const live = { ...session, id: id(1), content_id: id(2) };
const tab = "/live/" + live.id;
const head = { ...first, id: id(3) };
const tail = { ...last, id: id(4), text: "仅用于显示的原文" };
const scrollKey = "live.reading.transcriptScroll";
const position = { content: live.content_id, source: tail.id, start: 0, offset: -15 };

function remember(anchor?: typeof position) {
  const { setTabValue } = useLayoutStore.getState();
  setTabValue(tab, scrollKey, "735");
  if (anchor) setTabValue(tab, transcriptAnchorKey, JSON.stringify(anchor));
}

function reader() {
  const load = vi.fn();
  function page(
    cursor: string | null,
    {
      full = false,
      busy = false,
      failed = false,
      count = 1,
      taskStart = null as number | null,
    } = {},
  ) {
    return (
      <TabIdentityContext value={tab}>
        <LiveWorkbench
          session={live}
          segments={full ? [head, tail] : [head]}
          timeline={null}
          hasMore={!!cursor}
          taskStart={taskStart}
          pagination={{ cursor, count, busy, failed, load }}
        />
      </TabIdentityContext>
    );
  }
  const view = render(page("first", { busy: true }));
  const panel = screen.getByLabelText("逐字稿分片");
  function measure(height: number, second = 720) {
    Object.defineProperties(panel, {
      clientHeight: { configurable: true, value: 100 },
      scrollHeight: { configurable: true, value: height },
    });
    panel.getBoundingClientRect = () => new DOMRect(0, 20, 300, 100);
    for (const row of panel.getElementsByTagName("article")) {
      const top = row.dataset.segmentId === tail.id ? second : 0;
      row.getBoundingClientRect = () => new DOMRect(0, 20 + top - panel.scrollTop, 300, 70);
    }
  }
  measure(480);
  return {
    panel,
    load,
    measure,
    unmount: view.unmount,
    update: (...args: Parameters<typeof page>) => view.rerender(page(...args)),
  };
}

it("已加载页底仍保存原分片。冷缓存首屏可滚时先补页，重排后恢复原句相对位置", () => {
  const previous = reader();
  previous.update("later", { full: true, count: 2 });
  previous.measure(835);
  fireEvent.scroll(previous.panel, { target: { scrollTop: 735 } });
  previous.unmount();
  const saved = useLayoutStore.getState().viewStates[tab]?.values;
  expect(saved?.[scrollKey]).toBe("735");
  expect(JSON.parse(saved?.[transcriptAnchorKey] ?? "null")).toEqual(position);
  expect(JSON.stringify(saved)).not.toContain(tail.text);
  const next = reader();
  next.update("first");
  next.update("first");
  expect(next.load).toHaveBeenCalledTimes(1);
  expect(next.panel.scrollTop).toBe(0);
  next.update("second", { count: 2 });
  expect(next.load).toHaveBeenCalledTimes(2);
  next.update(null, { full: true, busy: true, count: 3 });
  next.measure(1600, 1100);
  next.update(null, { full: true, count: 3 });
  expect(next.panel.scrollTop).toBe(1115);
  expect(next.load).toHaveBeenCalledTimes(2);
});

it("像素旧记录到达可滚范围后再恢复，单页不依赖后续游标", () => {
  remember();
  const next = reader();
  next.update("first");
  expect(next.load).toHaveBeenCalledTimes(1);
  expect(next.panel.scrollTop).toBe(0);
  next.measure(1400);
  next.update(null, { count: 2 });
  expect(next.panel.scrollTop).toBe(735);
  next.unmount();
  const single = reader();
  single.measure(1300);
  single.update(null);
  expect(single.panel.scrollTop).toBe(735);
  expect(single.load).not.toHaveBeenCalled();
});

it.each(["wheel", "keydown", "pointerdown", "scroll", "search"])(
  "用户接管 %s 后迟到的分片不再抢位",
  (method) => {
    remember(position);
    const next = reader();
    next.update("first");
    expect(next.load).toHaveBeenCalledTimes(1);
    if (method === "wheel") fireEvent.wheel(next.panel);
    if (method === "keydown") fireEvent.keyDown(next.panel, { key: "PageDown" });
    if (method === "pointerdown") fireEvent.pointerDown(next.panel);
    if (method === "scroll") fireEvent.scroll(next.panel, { target: { scrollTop: 42 } });
    if (method === "search")
      fireEvent.change(screen.getByLabelText("搜索整场逐字稿"), { target: { value: "无匹配" } });
    const current = next.panel.scrollTop;
    next.update(null, { full: true, busy: true, count: 2 });
    next.measure(1600);
    next.update(null, { full: true, count: 2 });
    expect(next.panel.scrollTop).toBe(current);
    expect(next.load).toHaveBeenCalledTimes(1);
  },
);

it("任务明确定位时旧阅读位置不自动补页", () => {
  remember(position);
  const next = reader();
  next.update("first", { taskStart: head.start_ms });
  expect(next.load).not.toHaveBeenCalled();
  expect(next.panel.scrollTop).toBe(0);
});

it("原分片消失不使用相似时间，内容标识变化不请求后续页", () => {
  remember(position);
  const gone = reader();
  gone.update(null);
  expect(screen.getByText(/原分片已不在/)).toBeVisible();
  expect(gone.panel.scrollTop).toBe(0);
  gone.unmount();
  remember({ ...position, content: id(6) });
  const other = reader();
  other.update("first");
  expect(screen.getByText(/原逐字稿已更换/)).toBeVisible();
  expect(other.load).not.toHaveBeenCalled();
});

it("游标重复、翻页失败或超过十页时停止自动补页", () => {
  remember(position);
  const repeated = reader();
  repeated.update("first");
  repeated.update("first", { count: 2 });
  expect(repeated.load).toHaveBeenCalledTimes(1);
  expect(screen.getByText(/已暂停自动加载/)).toBeVisible();
  repeated.unmount();
  const failed = reader();
  failed.update("next", { failed: true });
  expect(screen.getByText(/暂时无法恢复/)).toBeVisible();
  expect(failed.load).not.toHaveBeenCalled();
  failed.unmount();
  const long = reader();
  for (let i = 1; i <= 12; i++) long.update("page" + String(i), { count: i });
  expect(long.load).toHaveBeenCalledTimes(10);
  expect(screen.getByText(/已暂停自动加载/)).toBeVisible();
});

it("旧像素记录失去原内容归属时不回退到其他稿件，范围缩短时明确说明", () => {
  remember();
  useLayoutStore
    .getState()
    .setTabValue(tab, "live.reading.visit", JSON.stringify({ content: id(8) }));
  const changed = reader();
  changed.update("next");
  expect(changed.load).not.toHaveBeenCalled();
  expect(screen.getByText(/原逐字稿已更换/)).toBeVisible();
  changed.unmount();
  useLayoutStore.getState().setTabValue(tab, "live.reading.visit", "null");
  const shorter = reader();
  shorter.update(null);
  expect(screen.getByText(/原阅读位置超出当前逐字稿范围/)).toBeVisible();
  expect(shorter.panel.scrollTop).toBe(380);
});

it("隐藏页不补读，切到时间轴后返回不重新发起定位", () => {
  remember(position);
  const next = reader();
  Object.defineProperty(next.panel, "clientHeight", { configurable: true, value: 0 });
  next.update("first");
  expect(next.load).not.toHaveBeenCalled();
  next.measure(480);
  next.update("first");
  expect(next.load).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "时间轴" }));
  next.update("second", { count: 2 });
  fireEvent.click(screen.getByRole("button", { name: "逐字稿" }));
  expect(next.load).toHaveBeenCalledTimes(1);
  expect(next.panel.scrollTop).toBe(0);
});

it("从时间轴显式查原句时不会同时补读上次停留的逐字稿", () => {
  remember(position);
  useLayoutStore.getState().setTabValue(tab, "live.reading.panel", JSON.stringify("时间轴"));
  const load = vi.fn();
  const entry = timeline.entries[0];
  if (!entry) throw new Error("缺少主题样本");
  render(
    <TabIdentityContext value={tab}>
      <LiveWorkbench
        session={live}
        segments={[head]}
        timeline={{
          ...timeline,
          content_id: live.content_id,
          entries: [{ ...entry, anchor_ids: [head.anchor_id] }],
        }}
        hasMore
        pagination={{ cursor: "first", count: 1, busy: false, failed: false, load }}
      />
    </TabIdentityContext>,
  );
  const panel = screen.getByLabelText("逐字稿分片");
  Object.defineProperty(panel, "clientHeight", { configurable: true, value: 100 });
  fireEvent.click(screen.getByRole("button", { name: "查看关联逐字稿" }));
  expect(screen.getByText("已定位关联分片")).toBeVisible();
  expect(load).not.toHaveBeenCalled();
});

const proofSegment = {
  ...head,
  corrected_version_id: id(6),
  text: "校对句。",
  raw_text: "原句。",
  correction_evidence: {
    source: "model" as const,
    edits: [
      {
        start: 0,
        end: 1,
        original: "原",
        replacement: "校对",
        reason: "依据内容不应保存",
        kind: "term" as const,
        attention: false,
      },
    ],
    uncertain_terms: [],
  },
};

function compareReader() {
  const page = (busy: boolean) => (
    <TabIdentityContext value={tab}>
      <LiveWorkbench
        session={live}
        segments={[proofSegment]}
        timeline={null}
        pagination={{ cursor: null, count: 1, busy, failed: false, load: vi.fn() }}
      />
    </TabIdentityContext>
  );
  const view = render(page(true));
  const panel = screen.getByLabelText("逐字稿分片");
  const choose = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
  const measure = (top: number, proofTop: number) => {
    Object.defineProperties(panel, {
      clientHeight: { configurable: true, value: 100 },
      scrollHeight: { configurable: true, value: 1000 },
    });
    panel.getBoundingClientRect = () => new DOMRect(0, top, 300, 100);
    const article = panel.querySelector("article");
    if (!article) throw Error("缺少原句");
    article.getBoundingClientRect = () => new DOMRect(0, top + 50 - panel.scrollTop, 300, 21);
    const evidence = panel.querySelector("[data-comparison-source]");
    if (evidence)
      evidence.getBoundingClientRect = () =>
        new DOMRect(0, top + proofTop - panel.scrollTop, 300, 300);
  };
  return { panel, choose, measure, unmount: view.unmount, ready: () => view.rerender(page(false)) };
}

it("对照依据独占一屏时按同源依据恢复，弃用依据时定位正文，续读记录不含明文", () => {
  const view = compareReader();
  view.choose("修改对照");
  view.measure(20, 260);
  fireEvent.scroll(view.panel, { target: { scrollTop: 315 } });
  view.unmount();
  const saved = useLayoutStore.getState().viewStates[tab]?.values;
  expect(JSON.parse(saved?.[transcriptAnchorKey] ?? "null")).toEqual({
    content: live.content_id,
    source: head.id,
    start: 0,
    comparison: true,
    offset: -55,
  });
  expect(JSON.stringify(saved)).not.toContain("依据内容不应保存");
  const next = compareReader();
  next.measure(20, 430);
  next.ready();
  expect(next.panel.scrollTop).toBe(485);
  next.unmount();
  useLayoutStore.getState().setTabValue(tab, "live.reading.edition", JSON.stringify("corrected"));
  const plain = compareReader();
  plain.measure(20, 430);
  plain.ready();
  expect(plain.panel.scrollTop).toBe(50);
});

it.each([true, false])("从依据切回原稿时只有工作区遮住原句才移动外层视口，遮挡 %s", (hidden) => {
  const view = compareReader();
  view.choose("修改对照");
  view.measure(hidden ? window.innerHeight + 12 : 30, 260);
  view.panel.scrollTop = 315;
  const reveal = vi.spyOn(view.panel, "scrollIntoView");
  view.choose("原稿");
  expect(view.panel.scrollTop).toBe(50);
  expect(reveal).toHaveBeenCalledTimes(hidden ? 1 : 0);
  if (hidden) expect(reveal).toHaveBeenCalledWith({ block: "nearest", inline: "nearest" });
  expect(screen.getByRole("button", { name: "原句。" })).toBeVisible();
});

it.each(["true", 1, false])("续读不接受伪造的依据定位标记 %s", (comparison) => {
  remember({ ...position, ...{ comparison } });
  const view = reader();
  view.update("later");
  expect(screen.getByText(/位置无效/)).toBeVisible();
  expect(view.load).not.toHaveBeenCalled();
});

it.each([true, false])("刷新拆句后按阅读位置续读，主引用合句仍在首行 %s", (visible) => {
  const joined = { ...head, text: "开盘。因为", audio_gap_after: false };
  const target = { ...tail, sequence_no: 1, start_ms: head.end_ms };
  const topic = {
    ...timeline,
    content_id: live.content_id,
    entries: timeline.entries.map((entry) => ({ ...entry, anchor_ids: [target.anchor_id] })),
    missing_ranges: [],
  };
  const view = render(
    <TabIdentityContext value={tab}>
      <LiveWorkbench
        session={live}
        segments={[joined, target]}
        timeline={topic}
        openPanel="时间轴"
      />
    </TabIdentityContext>,
  );
  fireEvent.click(screen.getByRole("button", { name: "查看关联逐字稿" }));
  const panel = screen.getByLabelText("逐字稿分片");
  Object.defineProperties(panel, {
    clientHeight: { value: 100 },
    scrollHeight: { value: 1300 },
  });
  panel.getBoundingClientRect = () => new DOMRect(0, 20, 300, 100);
  const current = screen.getByText("因为" + target.text).closest("article");
  if (!current) throw Error("没有找到目标合句");
  expect(current).toHaveAttribute("aria-current", "true");
  for (const row of panel.getElementsByTagName("article")) {
    const top = row === current ? 5 : -70;
    row.getBoundingClientRect = () => new DOMRect(0, visible ? top : top + 75, 300, 60);
  }
  fireEvent.scroll(panel, { target: { scrollTop: 735 } });
  view.unmount();
  const saved = useLayoutStore.getState().viewStates[tab]?.values;
  expect(JSON.parse(saved?.[transcriptAnchorKey] ?? "null")).toEqual(
    visible ? position : { ...position, source: head.id },
  );
  const next = reader();
  next.update(null, { full: true, busy: true, count: 2 });
  next.measure(1600, 1100);
  next.update(null, { full: true, count: 2 });
  expect(next.panel.scrollTop).toBe(visible ? 1115 : 15);
});
