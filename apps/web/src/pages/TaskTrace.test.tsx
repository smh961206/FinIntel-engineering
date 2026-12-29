import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { it, expect } from "vitest";
import { App } from "../App";
import { taskFixture } from "../test/fixtures";
import { server } from "../test/server";
import { TaskTraceContent } from "./TaskTrace";

const endpoint = "*/api/v1/tasks/" + taskFixture.id;
const created_at = taskFixture.updated_at;
const version = "00000000-0000-4000-8000-000000000801";
const template = "00000000-0000-4000-8000-000000000802";
const source = "00000000-0000-4000-8000-000000000803";
const prompt = { id: version, template_id: template, code: "PT-025", revision: 3 };
const run = {
  id: source,
  attempt_no: 2,
  created_at,
  scene: "PT-025",
  provider: "fixture",
  model_id: "model-A",
  config_version: "config-B",
  runtime_revision: 7,
  simulated: false,
  model_versions: ["model-v8"],
  prompts: [prompt],
};
const call = {
  id: version,
  run_id: source,
  attempt_no: 2,
  created_at,
  provider: "fixture",
  model_id: "model-A",
  model_version: "model-v8",
  service: "chat",
  tool: null,
  state: "settled",
  amount: "0.00000001",
  currency: "CNY",
  estimated: false,
  input_tokens: 24,
  output_tokens: 3,
  audio_seconds: null,
  pages: null,
};

it.each([
  {
    kind: "live_segment.classify_entities",
    steps: ["来源校对", "核对实体", "发布关联"],
    note: "无外部调用。",
  },
  {
    kind: "live.partial_report",
    steps: ["检查覆盖范围", "生成并校验报告", "发布"],
    note: "当前模型调用为离线回放。",
  },
  {
    kind: "live.partial_report.index",
    steps: ["读取冻结报告", "建立本地分块", "保存"],
    note: "无外部调用。",
  },
])("辅助任务展示对应执行步骤：$kind", ({ kind, steps, note }) => {
  render(
    <TaskTraceContent id={taskFixture.id} section="timeline" phase="SUCCESS/1" taskKind={kind} />,
  );
  const list = within(screen.getByRole("list", { name: "辅助任务步骤" }));
  for (const step of steps) expect(list.getByText(new RegExp(step))).toBeVisible();
  expect(screen.getByText(note)).toBeVisible();
});

type TestTaskOverrides = Partial<Omit<typeof taskFixture, "context">> & {
  context?: Partial<NonNullable<typeof taskFixture.context>>;
};

async function setup(overrides: TestTaskOverrides = {}) {
  server.use(
    http.get(endpoint, () => HttpResponse.json({ ...taskFixture, state: "SUCCESS", ...overrides })),
    http.get(endpoint + "/attempts", () =>
      HttpResponse.json({ items: [], next_cursor: null, total_count: 0 }),
    ),
  );
  window.history.replaceState({}, "", "/tasks/" + taskFixture.id);
  render(<App />);
  const user = userEvent.setup();
  await user.click(await screen.findByText("更多详情", {}, { timeout: 5000 }));
  return user;
}

it("调用先展示总数与账单，密集明细默认收起，未结金额保持可见且续页失败可重试", async () => {
  let fail = true;
  const requests: string[] = [];
  server.use(
    http.get(endpoint + "/trace", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params.get("section") ?? "");
      if (!params.has("cursor"))
        return HttpResponse.json({
          items: [
            call,
            {
              ...call,
              id: template,
              attempt_no: 1,
              state: "unknown",
              amount: null,
              input_tokens: null,
              output_tokens: null,
            },
          ],
          total_count: 11,
          next_cursor: "more",
        });
      if (fail) return new HttpResponse(null, { status: 503 });
      return HttpResponse.json({
        items: [{ ...call, amount: "2.30000000", estimated: true, audio_seconds: "30" }],
        total_count: 11,
        next_cursor: null,
      });
    }),
  );
  const user = await setup({
    context: {
      bills: [
        {
          currency: "CNY",
          amount: "0.170872",
          estimated: false,
          pending: true,
          unknown: true,
        },
      ],
    },
  });
  const callsSection = within(await screen.findByRole("region", { name: "调用明细" }));
  expect(await screen.findByText("共 11 条调用记录")).toBeVisible();
  expect(callsSection.getByText(/^费用/)).toHaveTextContent("¥0.17 · 待结算 · 待对账");
  await waitFor(() =>
    expect(new Set(requests)).toEqual(new Set(["timeline", "calls", "relations", "versions"])),
  );
  expect(screen.getByText("第 2 次尝试 · 本页 1 次供应商调用")).toBeVisible();
  expect(screen.getAllByText("fixture 调用 · 1 条记录")).toHaveLength(2);
  expect(screen.queryByText("输入 24 Token · 输出 3 Token")).not.toBeInTheDocument();
  expect(callsSection.getByText("待对账")).toBeVisible();
  await user.click(callsSection.getByRole("button", { name: "展开fixture 调用 1 条记录明细" }));
  expect(screen.getByText("输入 24 Token · 输出 3 Token")).toBeVisible();
  expect(screen.queryByText(/调用 #00000000/)).toBeNull();
  const technical = screen.getAllByRole("button", {
    name: /查看调用 #00000000 技术标识/,
  })[0];
  if (!technical) throw new Error("缺少调用技术标识入口");
  await user.click(technical);
  expect(screen.getByText(/调用 #00000000 · 运行 #00000000/)).toBeVisible();
  await user.click(callsSection.getByRole("button", { name: "下一页" }));
  await screen.findByText("下一页加载失败", {}, { timeout: 5000 });
  expect(screen.getByText("<¥0.0001")).toBeVisible();
  fail = false;
  await user.click(callsSection.getByRole("button", { name: "重试加载" }));
  await user.click(callsSection.getByRole("button", { name: "展开fixture 调用 1 条记录明细" }));
  expect(await screen.findByText("¥2.30（含估算）")).toBeVisible();
  expect(screen.getByText(/音频 30 秒/)).toBeVisible();
  expect(requests).toContain("calls");
}, 10000);

it.each([call.amount, "2.00", "0.00000002"])(
  "单笔结算只合并与明细精确一致的任务合计 %s",
  async (amount) => {
    server.use(
      http.get(endpoint + "/trace", ({ request }) =>
        HttpResponse.json(
          new URL(request.url).searchParams.get("section") === "calls"
            ? { items: [{ ...call, attempt_no: 1 }], next_cursor: null, total_count: 1 }
            : { items: [], next_cursor: null, total_count: 0 },
        ),
      ),
    );
    await setup({
      attempt_no: 1,
      context: {
        bills: [
          {
            currency: "CNY",
            amount,
            estimated: false,
            pending: false,
            unknown: false,
            tokens: 27,
            audio_seconds: null,
          },
        ],
      },
    });
    const section = within(screen.getByRole("region", { name: "调用明细" }));
    expect(await section.findByTitle("¥0.00000001")).toHaveTextContent("<¥0.0001");
    expect(section.getByRole("link", { name: "查看该笔预留" })).toHaveAttribute(
      "href",
      "/settings/billing?reservation=" + call.id,
    );
    expect(section.queryByText(/次供应商调用|fixture 调用 · 1 条记录/)).toBeNull();
    if (amount === call.amount) expect(section.queryByText("共 1 条调用记录")).toBeNull();
    else if (amount === "2.00") expect(section.getByText("¥2.00")).toBeVisible();
    else {
      expect(section.getByText("共 1 条调用记录")).toBeVisible();
      expect(section.getAllByText("<¥0.0001")).toHaveLength(2);
    }
  },
);

it("合并结算下分别展示两次供应商请求及各自费用和技术标识", async () => {
  server.use(
    http.get(endpoint + "/trace", ({ request }) => {
      const section = new URL(request.url).searchParams.get("section");
      if (section !== "calls")
        return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
      return HttpResponse.json({
        items: [
          {
            ...call,
            service: "asr",
            amount: "0.00173334",
            cost_sources: [{ source: "reported", amount: "0.00173334" }],
            audio_seconds: "6.074",
            supplier_attempts: [
              {
                role: "initial",
                preprocessing: "pcm16-v1",
                provider_request_id: "request-first",
                outcome: "empty",
                duration_seconds: "3.037",
                amount: "0.00086667",
                currency: "CNY",
                input_tokens: 0,
                output_tokens: 0,
                audio_seconds: "3.037",
                pages: 0,
              },
              {
                role: "empty_recovery",
                preprocessing: "gain-v1",
                provider_request_id: "request-second",
                outcome: "empty",
                duration_seconds: "3.037",
                amount: "0.00086667",
                currency: "CNY",
                input_tokens: 0,
                output_tokens: 0,
                audio_seconds: "3.037",
                pages: 0,
              },
            ],
          },
        ],
        total_count: 1,
        next_cursor: null,
      });
    }),
  );
  const user = await setup();

  expect(await screen.findByText("共 1 条调用记录")).toBeVisible();
  expect(screen.getByText("第 2 次尝试 · 2 次供应商调用")).toBeVisible();
  expect(screen.getByText("合并结算含 2 次供应商请求")).toBeVisible();
  expect(screen.getAllByText(/音频 3 秒/)).toHaveLength(2);
  expect(screen.getByText(/首次识别 · 原始音频 · 空文本/)).toBeVisible();
  expect(screen.getByText(/空文本恢复 · 自动增益 · 空文本/)).toBeVisible();
  expect(screen.getAllByText("¥0.0009")).toHaveLength(2);
  expect(screen.getAllByText(/按供应商用量估算/)).toHaveLength(2);
  expect(screen.getByText("¥0.0017 · 按供应商报告用量计价")).toBeVisible();
  expect(screen.getByRole("link", { name: "查看该笔预留" })).toHaveAttribute(
    "href",
    "/settings/billing?reservation=" + call.id,
  );

  await user.click(screen.getByRole("button", { name: "查看首次识别的供应商请求标识" }));
  expect(screen.getByText("供应商请求 #request-first")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "查看空文本恢复的供应商请求标识" }));
  expect(screen.getByText("供应商请求 #request-second")).toBeVisible();
});

it("模型调用可展开本次实际发送的编译结果、样本输入与修复上下文", async () => {
  server.use(
    http.get(endpoint + "/trace", ({ request }) => {
      const section = new URL(request.url).searchParams.get("section");
      if (section !== "calls")
        return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
      return HttpResponse.json({
        items: [
          {
            ...call,
            prompt_snapshot: {
              messages: [
                { role: "system", kind: "instruction", content: "冻结的校对指令" },
                { role: "user", kind: "input", content: "本次样本逐字稿" },
                { role: "assistant", kind: "previous_output", content: "上一次无效输出" },
                { role: "system", kind: "repair", content: "修复要求：只返回合法 JSON" },
                { role: "user", kind: "tool_result", content: "工具返回值" },
              ],
              messages_hash: "a".repeat(64),
            },
          },
          { ...call, id: template, prompt_snapshot: null },
        ],
        total_count: 2,
        next_cursor: null,
      });
    }),
  );
  const user = await setup({ kind: "live_segment.correct" });
  expect(await screen.findByText("共 2 条调用记录")).toBeVisible();
  expect(screen.getByText(/真实模型校对会在同一次请求中携带冻结的财经词库/)).toBeVisible();
  expect(screen.queryByText("冻结的校对指令")).not.toBeInTheDocument();
  const toggle = screen.getByRole("button", { name: /查看编译后的提示词.*5 段消息/ });
  await user.click(toggle);
  expect(screen.getByText("提示词指令 · 1")).toBeVisible();
  expect(screen.getByText("样本输入 · 2")).toBeVisible();
  expect(screen.getByText("本次样本逐字稿")).toBeVisible();
  expect(screen.getByText("上次模型输出 · 3")).toBeVisible();
  expect(screen.getByText("上一次无效输出")).toBeVisible();
  expect(screen.getByText("修复要求：只返回合法 JSON")).toBeVisible();
  expect(screen.getByText("工具结果 · 5")).toBeVisible();
  expect(screen.getAllByText("实际角色 user")).toHaveLength(2);
  expect(screen.getByText("该调用未保存编译后的提示词。")).toBeVisible();
});

it.each([
  ["SUCCESS", "legacy", "历史任务采用本地直通"],
  ["SUCCESS", "simulated", "离线模拟校对"],
  ["SUCCESS", "model", "已确认由模型校对"],
  ["SUCCESS", "unknown", "无法确认是否调用过模型"],
  ["SUCCESS", null, "无法确认是否调用过模型"],
  ["QUEUED", null, "校对任务排队中"],
  ["WAITING_BUDGET", null, "校对任务等待预算"],
  ["WAITING_AUTH", null, "校对任务等待授权"],
  ["RUNNING", null, "校对任务运行中"],
  ["FAILED", null, "校对任务失败"],
] as const)("校对调用明细为空时区分任务状态 %s 和来源 %s", async (state, source, label) => {
  server.use(
    http.get(endpoint + "/trace", () =>
      HttpResponse.json({ items: [], total_count: 0, next_cursor: null }),
    ),
  );
  await setup({
    kind: "live_segment.correct",
    state,
    context: {
      correction_source: source,
      result_summary: source === "legacy" ? "历史直通，保留原稿" : "采纳 0 处校对修改",
      result_detail: { text: "原稿", source_text: "原稿", version_id: "v", edits: [] },
    },
  });
  const details = within(await screen.findByRole("region", { name: "调用明细" }));
  expect(await details.findByText(new RegExp(label))).toBeVisible();
  expect(details.queryByText(/不读取真实词库/)).toBeNull();
  if (source !== "legacy") expect(details.queryByText(/直通|未调用.*模型/)).toBeNull();
  if (source === "legacy") {
    expect(screen.getByText("历史直通，保留原稿")).toBeInTheDocument();
    expect(screen.getByLabelText("保留的逐字稿原文")).toHaveTextContent("原稿");
  }
});

it.each([
  [{ context: { simulated: true } }, "离线模拟校对"],
  [{ reason: "CORRECTION_USAGE_UNKNOWN" }, "校对调用结果待核对"],
] as const)("兼容旧版模拟标记和费用未决状态 %s", async (overrides, label) => {
  server.use(
    http.get(endpoint + "/trace", () =>
      HttpResponse.json({ items: [], total_count: 0, next_cursor: null }),
    ),
  );
  await setup({ kind: "live_segment.correct", ...overrides });
  expect(await screen.findByText(new RegExp(label))).toBeVisible();
});

it("同页相同编号只出现一次，保留依赖、同场和重跑关系", async () => {
  server.use(
    http.get(endpoint + "/trace", ({ request }) => {
      if (new URL(request.url).searchParams.get("section") !== "relations")
        return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
      return HttpResponse.json({
        items: [
          ...["related", "upstream", "downstream", "original", "rerun"].map((relation) => ({
            id: source,
            kind: "live.summary",
            state: "SUCCESS",
            relation,
            ...(relation === "upstream" ? { business_role: "source_corrections" } : {}),
          })),
          ...["downstream", "related", "rerun"].map((relation, index) => ({
            id: [version, template, taskFixture.id][index],
            kind: "live.summary",
            state: "SUCCESS",
            relation,
          })),
        ],
        total_count: 8,
        next_cursor: null,
      });
    }),
    http.get("*/api/v1/tasks/" + source, () => HttpResponse.json({ ...taskFixture, id: source })),
    http.get("*/api/v1/tasks/" + source + "/attempts", () =>
      HttpResponse.json({ items: [], total_count: 0, next_cursor: null }),
    ),
  );
  const user = await setup();
  expect(screen.getByRole("region", { name: "关联任务" })).toBeVisible();
  expect(screen.getByRole("region", { name: "上游来源" })).toBeVisible();
  expect(screen.getByRole("region", { name: "下游影响" })).toBeVisible();
  expect(screen.getByRole("region", { name: "同场生成任务" })).toBeVisible();
  expect(screen.getByRole("region", { name: "重跑关系" })).toBeVisible();
  const links = within(screen.getByRole("region", { name: "关联任务" })).getAllByRole("link");
  expect(links).toHaveLength(4);
  expect(links.filter((el) => el.getAttribute("href") === "/tasks/" + source)).toHaveLength(1);
  const upstream = within(screen.getByRole("region", { name: "上游来源" }));
  for (const label of ["来源校对", "下游", "同场生成", "原任务", "重跑任务"]) {
    expect(await upstream.findByRole("link", { name: new RegExp(label) })).toHaveAttribute(
      "href",
      "/tasks/" + source,
    );
  }
  await user.click(screen.getByRole("link", { name: /原任务/ }));
  await waitFor(() => expect(window.location.pathname).toBe("/tasks/" + source));
});

it.each([true, false])("按需展开执行时绑定的模板，校验版本一致性 %s", async (matches) => {
  let reads = 0;
  server.use(
    http.get(endpoint + "/trace", ({ request }) =>
      new URL(request.url).searchParams.get("section") === "versions"
        ? HttpResponse.json({ items: [run], next_cursor: null, total_count: 1 })
        : HttpResponse.json({ items: [], next_cursor: null, total_count: 0 }),
    ),
    http.get("*/api/v1/prompt-versions/" + version, () => {
      reads++;
      return HttpResponse.json({ ...prompt, revision: matches ? 3 : 4, body: "冻结模板正文" });
    }),
  );
  await setup();
  const user = userEvent.setup();
  expect(screen.getByRole("region", { name: "模型与版本" })).toBeVisible();
  const versions = await screen.findByRole("button", {
    name: "展开PT-025 · 第 2 次尝试的模型、版本与冻结模板",
  });
  expect(versions).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByText(/模型回执版本/)).toBeNull();
  await user.click(versions);
  const template = screen.getByRole("button", { name: "查看冻结模板 PT-025 · V3" });
  expect(template).toHaveTextContent("PT-025 · V3");
  expect(screen.getByText(/模型回执版本 model-v8/)).toBeVisible();
  expect(screen.getByText(/配置版本 config-B · 运行配置 V7/)).toBeVisible();
  expect(screen.queryByText("冻结模板正文")).toBeNull();
  expect(reads).toBe(0);
  await user.click(template);
  if (matches) {
    expect(await screen.findByText("冻结模板正文")).toBeVisible();
    expect(reads).toBe(1);
  } else {
    expect(await screen.findByText(/版本与任务记录不一致/)).toBeVisible();
    expect(screen.queryByText("冻结模板正文")).toBeNull();
    expect(reads).toBe(1);
  }
});

it("执行版本较多时先显示每次运行的模型摘要，再按需展开冻结模板", async () => {
  let reads = 0;
  const runs = Array.from({ length: 4 }, (_, index) => ({
    ...run,
    id: `00000000-0000-4000-8000-0000000008${10 + index}`,
    attempt_no: index + 1,
  }));
  server.use(
    http.get(endpoint + "/trace", ({ request }) =>
      new URL(request.url).searchParams.get("section") === "versions"
        ? HttpResponse.json({ items: runs, next_cursor: null, total_count: runs.length })
        : HttpResponse.json({ items: [], next_cursor: null, total_count: 0 }),
    ),
    http.get("*/api/v1/prompt-versions/" + version, () => {
      reads++;
      return HttpResponse.json({ ...prompt, body: "按需读取的冻结模板" });
    }),
  );
  await setup();
  const user = userEvent.setup();
  expect(screen.queryByText(/模型回执版本 model-v8/)).not.toBeInTheDocument();
  expect(screen.queryByText("配置版本 config-B · 运行配置 V7")).not.toBeInTheDocument();
  const expand = screen.getByRole("button", {
    name: "展开PT-025 · 第 1 次尝试的模型、版本与冻结模板",
  });
  await user.click(expand);
  expect(screen.getByText(/模型回执版本 model-v8/)).toBeVisible();
  expect(screen.getByText("配置版本 config-B · 运行配置 V7")).toBeVisible();
  expect(reads).toBe(0);
  await user.click(screen.getByRole("button", { name: "查看冻结模板 PT-025 · V3" }));
  expect(await screen.findByText("按需读取的冻结模板")).toBeVisible();
  expect(reads).toBe(1);
});

it("未接入的接口明确显示失败，成功重试后才显示空状态", async () => {
  let fail = true;
  server.use(
    http.get(endpoint + "/trace", () =>
      fail
        ? new HttpResponse(null, { status: 404 })
        : HttpResponse.json({ items: [], next_cursor: null, total_count: 0 }),
    ),
  );
  await setup();
  expect(screen.getByRole("region", { name: "关联任务" })).toBeVisible();
  const retry = await screen.findByRole("button", { name: "重试关联任务" });
  expect(screen.queryByText("暂无关联任务。")).toBeNull();
  fail = false;
  await userEvent.setup().click(retry);
  expect(await screen.findByText("暂无关联任务。")).toBeVisible();
});

it("无尝试记录仍直接展示入队、重试和完成步骤，未知耗时不补零", async () => {
  let reads = 0;
  server.use(
    http.get(endpoint + "/trace", ({ request }) => {
      const section = new URL(request.url).searchParams.get("section");
      if (section !== "timeline")
        return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
      reads++;
      const items = [
        "WAITING_AUTH",
        "QUEUED",
        "RUNNING",
        "RETRY_WAITING",
        "QUEUED",
        "RUNNING",
        "SUCCESS",
      ].map((state, i) => ({
        point_id: String(i),
        state,
        recorded_at: i === 6 ? null : created_at,
        attempt_no: i === 2 ? 1 : i === 5 ? 2 : null,
        duration_ms: [null, 0, 510, 1250, 20, 300, null][i],
      }));
      return HttpResponse.json({ items, total_count: items.length, next_cursor: null });
    }),
  );
  await setup();
  const list = await screen.findByRole("list", { name: "任务阶段" });
  expect(list).toBeVisible();
  expect(reads).toBe(1);
  const rows = Array.from(list.children).map((x) => x.textContent);
  const labels = [
    "等待授权耗时未知",
    "入队耗时 0 毫秒",
    "第 1 次执行耗时 510 毫秒",
    "重试等待耗时 1.25 秒",
    "入队耗时 20 毫秒",
    "第 2 次执行耗时 300 毫秒",
    "已完成时间未知",
  ];
  expect(rows).toHaveLength(labels.length);
  labels.forEach((label, i) => expect(rows[i]).toContain(label));
  expect(screen.queryByRole("button", { name: /执行步骤/ })).not.toBeInTheDocument();
  expect(list).toBeVisible();
});

it("时间线读取失败可以单独重试，不重新执行任务", async () => {
  let reads = 0;
  server.use(
    http.get(endpoint + "/trace", ({ request }) => {
      if (new URL(request.url).searchParams.get("section") !== "timeline")
        return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
      if (++reads === 1) return new HttpResponse(null, { status: 503 });
      return HttpResponse.json({
        items: [
          {
            point_id: "current",
            state: "SUCCESS",
            recorded_at: null,
            attempt_no: null,
            duration_ms: null,
          },
        ],
        total_count: 1,
        next_cursor: null,
      });
    }),
  );
  await setup();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "重试执行步骤" }));
  expect(await screen.findByText("时间未知")).toBeVisible();
  expect(reads).toBe(2);
});

it("从任务调用查看单笔预留，明细为空仍能回到已打开的同一任务", async () => {
  server.use(
    http.get(endpoint + "/trace", () =>
      HttpResponse.json({ items: [call], total_count: 1, next_cursor: null }),
    ),
    http.get("*/api/v1/external-services/usage", () =>
      HttpResponse.json({ items: [], total_count: 0, next_cursor: null }),
    ),
  );
  const user = await setup();
  await user.click(await screen.findByRole("link", { name: "查看该笔预留" }));
  expect(window.location.search).toBe("?reservation=" + call.id);
  const back = await screen.findByRole("link", { name: "返回任务详情" });
  expect(back).toHaveAttribute("href", "/tasks/" + taskFixture.id);
  await user.click(back);
  expect(await screen.findByTestId("task-detail-page")).toBeVisible();
});

it.each(["命中", "不完整", "重复", "拒绝", "接管", "重试"])(
  "按供应商请求号在当前任务精确查找，合并预留只记一笔（%s）",
  async (mode) => {
    const target = "Request-X2";
    const urls: string[] = [];
    const requestRow = {
      ...call,
      service: "asr",
      attempt_no: 3,
      supplier_attempts: [
        {
          role: "initial",
          preprocessing: "pcm16-v1",
          provider_request_id: "Request-X1",
          outcome: "empty",
          duration_seconds: "3.037",
          amount: "0.00086667",
          currency: "CNY",
          input_tokens: 0,
          output_tokens: 0,
          audio_seconds: "3.037",
          pages: 0,
        },
        {
          role: "empty_recovery",
          preprocessing: "gain-v1",
          provider_request_id: target,
          outcome: "text",
          duration_seconds: "3.037",
          amount: "0.00086667",
          currency: "CNY",
          input_tokens: 0,
          output_tokens: 0,
          audio_seconds: "3.037",
          pages: 0,
        },
      ],
      amount: "0.00173334",
    };
    let resume!: () => void;
    const release = new Promise<void>((resolve) => {
      resume = resolve;
    });
    server.use(
      http.get(endpoint + "/trace", async ({ request }) => {
        const params = new URL(request.url).searchParams;
        if (params.get("section") !== "calls")
          return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
        urls.push(request.url);
        if (!params.has("cursor"))
          return HttpResponse.json({
            items: [{ ...(mode === "重复" ? requestRow : call), id: template }],
            total_count: 11,
            next_cursor: "page-2",
          });
        if (mode === "拒绝")
          return HttpResponse.json({ title: "已失权", status: 403 }, { status: 403 });
        if (mode === "接管") await release;
        if (mode === "重试" && urls.length === 2) return new HttpResponse(null, { status: 422 });
        return HttpResponse.json({ items: [requestRow], total_count: 11, next_cursor: null });
      }),
    );
    const user = await setup();
    const region = within(await screen.findByRole("region", { name: "调用明细" }));
    await user.click(await region.findByRole("button", { name: "按请求号查找" }));
    const input = region.getByRole("textbox", { name: "供应商请求号" });
    await user.type(input, mode === "不完整" ? "Request-X" : target);
    expect(urls).toHaveLength(1);
    await user.keyboard("{Enter}");
    await waitFor(() => expect(urls).toHaveLength(2));
    expect(urls.join("")).not.toContain(target);
    expect(JSON.stringify(window.localStorage)).not.toContain(target);
    expect(window.location.href).not.toContain(target);
    if (mode === "拒绝") {
      await region.findByRole("button", { name: "重试外部服务调用明细" });
      expect(input).not.toBeInTheDocument();
      expect(region.queryByText(/共 11 条调用记录/)).toBeNull();
      return;
    }
    if (mode === "接管") {
      await user.click(input);
      resume();
      await region.findByText(/已停止自动定位/);
      await waitFor(() => expect(region.getByRole("button", { name: "查找" })).toBeEnabled());
      expect(input).toHaveFocus();
      expect(region.queryByText(/匹配请求/)).toBeNull();
      return;
    }
    if (mode === "不完整" || mode === "重复") {
      await region.findByText(mode === "重复" ? /多个请求使用同一编号/ : /未找到完整匹配/);
      expect(region.queryByText(/匹配请求/)).toBeNull();
      return;
    }
    if (mode === "重试") {
      await region.findByText(/未能核对该笔调用/);
      await user.click(region.getByRole("button", { name: "查找" }));
    }
    const match = await region.findByText("匹配请求 · 第 3 次尝试 · 空文本恢复");
    expect(match).toHaveFocus();
    expect(region.getByText("供应商请求 #" + target)).toBeVisible();
    expect(region.queryByText("供应商请求 #Request-X1")).toBeNull();
    const bill = region.getByRole("link", { name: "查看该笔预留" });
    expect(bill).toHaveAttribute("href", "/settings/billing?reservation=" + call.id);
    await user.click(region.getByRole("button", { name: "复制空文本恢复的供应商请求号" }));
    expect(await navigator.clipboard.readText()).toBe(target);
    await user.click(region.getByRole("button", { name: /查看调用 #00000000 技术标识/ }));
    for (const [label, value] of [
      ["预留编号", call.id],
      ["运行编号", call.run_id],
    ] as const) {
      await user.click(region.getByRole("button", { name: "复制" + label }));
      expect(await navigator.clipboard.readText()).toBe(value);
    }
  },
);
