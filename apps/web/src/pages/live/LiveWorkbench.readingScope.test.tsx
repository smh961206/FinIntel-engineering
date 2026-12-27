import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import { first, last, render, session, timeline } from "../../test/liveWorkbench";
import { documentGaps, readingListGaps } from "./InlineGaps";
import { LiveWorkbench } from "./LiveWorkbench";

const empty = { start_ms: first.end_ms, end_ms: 40000 };
const notice = "已识别，未返回文字";

it("没有文字的时间间隔不自动认定静音、空识别或缺失，只有已核验区间可展开", () => {
  const lines = [first, last];
  expect(documentGaps(undefined, undefined, [], lines).transcript).toEqual([]);
  const gaps = documentGaps(undefined, undefined, [empty], lines);
  expect(readingListGaps(gaps.transcript)).toEqual([]);
  expect(readingListGaps(gaps.transcript, true)).toEqual([
    { ...empty, reason: notice, emptyAsr: true },
  ]);
  const pending = documentGaps(undefined, undefined, [empty], lines, empty.end_ms - 1);
  expect(readingListGaps(pending.transcript, true)).toEqual([]);
});

it("三种逐字稿版本均隔离无文字提示，真实缺失保留，正文中的同名词仍可搜索复制", async () => {
  const user = userEvent.setup();
  const source = {
    ...first,
    text: "讨论未返回文字的情况。",
    raw_text: "讨论未返回文字的情形。",
    corrected_version_id: "v1",
  };
  render(
    <LiveWorkbench
      session={{
        ...session,
        analysis_progress: {
          audio_bps: 9000,
          transcript_bps: 5000,
          correction_bps: null,
          timeline_bps: null,
          empty_asr_ranges: [empty],
          task_id: null,
          summary_state: "NONE",
          summary_message: "",
        },
      }}
      segments={[source, last]}
      timeline={{
        ...timeline,
        missing_ranges: [
          { ...empty, reason: "ASR_MISSING" },
          { start_ms: 40000, end_ms: 50000, reason: "AUDIO_MISSING" },
          { start_ms: 50000, end_ms: last.start_ms, reason: "ASR_MISSING" },
        ],
      }}
    />,
  );
  const toggle = screen.getByRole("switch", { name: "显示无文字时段" });
  const panel = within(screen.getByLabelText("逐字稿分片"));
  expect(toggle).not.toBeChecked();
  expect(panel.queryByText(notice)).toBeNull();
  await user.click(toggle);
  const versions = within(screen.getByRole("group", { name: "逐字稿版本" }));
  const input = screen.getByRole("searchbox");
  for (const edition of ["校对稿", "原稿", "修改对照"]) {
    await user.click(versions.getByRole("button", { name: edition }));
    expect(panel.getByText(notice)).toBeVisible();
    expect(panel.getByText("音频缺失")).toBeVisible();
    expect(panel.getByText("转写缺失")).toBeVisible();
    fireEvent.change(input, { target: { value: "未返回文字" } });
    expect(screen.getByText("1 / 1")).toBeVisible();
    expect(screen.queryByRole("button", { name: /复制整场/ })).toBeNull();
    await user.click(screen.getByRole("button", { name: "清空逐字稿搜索" }));
    const raw = edition === "原稿";
    await user.click(screen.getByRole("button", { name: raw ? "复制整场原稿" : "复制整场逐字稿" }));
    expect(await navigator.clipboard.readText()).toBe(
      [raw ? source.raw_text : source.text, last.text].join("\n\n"),
    );
  }
  await user.click(toggle);
  expect(panel.queryByText(notice)).toBeNull();
  expect(panel.getByText("音频缺失")).toBeVisible();
  expect(panel.getByText("转写缺失")).toBeVisible();
});

it("从已结束场次进入总结，展开及搜索不带回范围套话，概览与原稿分别复制", async () => {
  const user = userEvent.setup();
  const scope = "未涉及财经内容。";
  const anchor = "00000000-0000-4000-8000-000000000003";
  const rows = Array.from({ length: 9 }, (_, index) => ({
    heading: "活动安排" + String(index + 1),
    text: "第" + String(index + 1) + "组领取资料。" + scope,
    anchor_ids: [anchor],
  }));
  render(
    <LiveWorkbench
      session={{
        ...session,
        platform_state: "OFFLINE",
        session_state: "CLOSED",
        ended_at: "2026-12-17T01:00:00Z",
      }}
      segments={[]}
      timeline={null}
      openPanel="总结"
      summary={{
        session_id: session.id,
        content_id: session.content_id,
        task_id: null,
        version: "a".repeat(64),
        title: "现场活动",
        brief: { heading: "核心摘要", text: "分组领取资料。" + scope, anchor_ids: [anchor] },
        sections: rows,
        citations: [
          {
            anchor_id: anchor,
            raw_version_id: "00000000-0000-4000-8000-000000000004",
            corrected_version_id: null,
            start_ms: 0,
            end_ms: 30000,
            raw_text: "请第一组到第九组依次领取资料。",
            text: "请第一组到第九组依次领取资料。",
            precision: "SEGMENT",
          },
        ],
        simulated: true,
        partial: false,
        gaps: [],
        limitations: [],
        transcribed_bps: 10000,
      }}
    />,
  );
  const region = within(screen.getByRole("region", { name: "整场总结" }));
  const article = region.getByRole("article");
  const fold = region.getByText("第9组领取资料。").closest("details");
  expect(fold?.open).toBe(false);
  const input = region.getByRole("searchbox");
  fireEvent.change(input, { target: { value: "财经内容" } });
  expect(article.querySelector("mark")).toBeNull();
  expect(fold?.open).toBe(false);
  fireEvent.change(input, { target: { value: "第9组" } });
  expect(fold?.open).toBe(true);
  expect(fold?.querySelector("mark[data-current]")).toHaveTextContent("第9组");
  expect(article).not.toHaveTextContent(scope);
  expect(region.queryByRole("button", { name: "复制整场总结" })).toBeNull();
  await user.click(region.getByRole("button", { name: "清空总结搜索" }));
  await user.click(region.getByRole("button", { name: "复制整场总结" }));
  const copied = await navigator.clipboard.readText();
  expect(copied).not.toContain(scope);
  expect(copied.match(/第\d组领取资料。/gu)).toEqual(
    rows.map((item) => item.text.replace(scope, "")),
  );
  await user.click(region.getByRole("button", { name: "查看原稿" }));
  await user.click(region.getByRole("button", { name: "复制总结原稿" }));
  const original = await navigator.clipboard.readText();
  expect(original.match(/未涉及财经内容。/gu)).toHaveLength(rows.length + 1);
  for (const item of rows) expect(original).toContain(item.text);
  await user.click(region.getByRole("button", { name: "返回概览" }));
  expect(article).not.toHaveTextContent(scope);
});
