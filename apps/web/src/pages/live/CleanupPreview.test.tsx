import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { api, type ApiSchemas } from "../../api/client";
import { CleanupPreview } from "./CleanupPreview";

vi.mock("../../api/client", () => ({ api: { GET: vi.fn() } }));

const preview: ApiSchemas["LiveCleanupPreview"] = {
  session_id: "live",
  checked_at: "2026-12-28T14:30:16Z",
  candidate_bytes: 2048,
  releasable_bytes: 0,
  blocks: ["第 1 次运行存在片界间隔，最大 2 毫秒", "尚未确认相关任务全部成功"],
  groups: [
    {
      run_no: 1,
      kind: "MKV",
      count: 15,
      size_bytes: 1024,
      allocated_bytes: 4096,
      equivalence: "ARCHIVE",
      reconstruction: "ARCHIVE",
    },
    {
      run_no: 1,
      kind: "TS",
      count: 148,
      size_bytes: 2048,
      allocated_bytes: 4096,
      equivalence: "UNCHECKED",
      reconstruction: "UNCHECKED",
    },
  ],
};
function mount() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <CleanupPreview sessionId="live" />
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

it("按需展开，保留核验限制，不能把副本长度显示成可回收量", async () => {
  const request = vi
    .mocked(api.GET)
    .mockReset()
    .mockResolvedValueOnce({ data: preview, response: new Response() });
  const user = mount();
  expect(request).not.toHaveBeenCalled();
  await user.tab();
  await user.keyboard("{Enter}");
  expect(await screen.findByText("保留副本的原因")).toBeVisible();
  expect(screen.getByText(/最大 2 毫秒/)).toBeVisible();
  expect(screen.getByText("0 B")).toBeVisible();
  expect(screen.getByText(/音视频待验证/)).toBeVisible();
  expect(screen.getByText(/保留分片/)).toBeVisible();
  expect(screen.getByText("保留正式录像")).toBeVisible();
  expect(request).toHaveBeenCalledTimes(1);
  await user.click(screen.getByText("收起清理预览"));
  expect(screen.queryByText("文件明细")).toBeNull();
});

it("刷新撤下错场结果，重试时分清部分数据与整场总量", async () => {
  vi.mocked(api.GET)
    .mockReset()
    .mockResolvedValueOnce({ data: preview, response: new Response() })
    .mockResolvedValueOnce({ data: { ...preview, session_id: "other" }, response: new Response() })
    .mockResolvedValueOnce({
      data: { ...preview, candidate_bytes: null },
      response: new Response(),
    });
  const user = mount();
  await user.click(screen.getByText("查看清理预览"));
  expect(await screen.findByText("文件明细")).toBeVisible();
  await user.click(screen.getByText("刷新预览"));
  expect(await screen.findByRole("alert")).toHaveTextContent("录制文件未变动");
  expect(screen.queryByText("文件明细")).toBeNull();
  await user.click(screen.getByText("重新核对"));
  expect(await screen.findByText("已核实的部分文件")).toBeVisible();
  expect(screen.getAllByText("未核实")).toHaveLength(2);
});

it("封存受保护时展示批次和双轨断点，不将未核实显示为无录像", async () => {
  const blocks = [
    "第 1 次运行 · 音频第 63 批（编号 62）尚未核验",
    "第 1 次运行 · 检测到 1 处双轨断点（00:56:03.898 至 00:56:05.342）",
  ];
  vi.mocked(api.GET)
    .mockReset()
    .mockResolvedValueOnce({
      data: { ...preview, blocks, groups: [], candidate_bytes: null },
      response: new Response(),
    });
  const user = mount();
  await user.click(screen.getByText("查看清理预览"));
  const reasons = await screen.findByRole("list", { name: "保留副本的原因" });
  for (const block of blocks) expect(reasons).toHaveTextContent(block);
  expect(screen.getAllByText("未核实")).toHaveLength(2);
  expect(screen.getByText("0 B")).toBeVisible();
  expect(screen.queryByText("文件明细")).toBeNull();
});
