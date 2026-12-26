import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, it } from "vitest";

import {
  navigationAvailable,
  navigationItemForPath,
  navigationItems,
} from "../components/navigation";
import {
  canReadSummary,
  defaultReadingPanel,
  readingPanels,
} from "../pages/live/sessionPresentation";
import { businessTemplates, supportsProvider } from "../pages/promptCatalog";
import { stageOptions } from "../pages/summaryStages";
import {
  defaultEdition,
  legacyEditions,
  manualEditions,
  replayLabel,
  summaryProfiles,
} from "../pages/summaryProfiles";
import { taskKindGroups, taskKinds } from "../pages/taskPresentation";

const root = resolve(process.cwd(), "../..");
const current = resolve(root, "docs/design/web-current.md");
const navigation = [
  ...navigationItems,
  { ...navigationItemForPath("/notifications"), group: "独立入口" },
];

// 开发索引只参与文档生成和检查，用户界面不显示内部任务编号。
const pageTasks: Record<string, string[]> = {
  "/": ["M0-05", "M1-02", "M1-06", "M1-08"],
  "/live": ["M1-02", "M1-03", "M1-04", "M1-07"],
  "/creators": ["M1-01"],
  "/tasks": ["M0-04", "M1-08"],
  "/contents": ["M2-05"],
  "/intelligence": ["M3-02", "M3-03"],
  "/research": ["M4-02"],
  "/knowledge": ["M4-01"],
  "/views": ["M3-04"],
  "/reports": ["M4-03"],
  "/glossary": ["M1-03"],
  "/prompts": ["M3-00", "M3-01"],
  "/settings": ["M0-03", "M1-06"],
  "/notifications": ["M1-09"],
};

it("所有一级导航及通知均可追溯至已登记任务，页面名称和路径与设计索引一致", () => {
  const plan = readFileSync(resolve(root, "docs/development/backlog.yaml"), "utf8");
  const ids = new Set(Array.from(plan.matchAll(/^- id: (\S+)$/gm), (match) => match[1]));
  const ui = readFileSync(resolve(root, "docs/design/ui-ux.md"), "utf8");
  expect(Object.keys(pageTasks)).toEqual(navigation.map(({ path }) => path));
  for (const { path, group, title } of navigation) {
    const tasks = pageTasks[path] ?? [];
    expect(tasks.length, path).toBeGreaterThan(0);
    expect(new Set(tasks).size, path).toBe(tasks.length);
    for (const id of tasks) expect(ids.has(id), `${path} 缺少任务 ${id}`).toBe(true);
    const section = path === "/notifications" ? "二级入口" : group;
    expect(ui).toContain(`| ${section} | ${title} | \`${path}\``);
  }
});

function renderReference() {
  const lines = [
    "# Web 当前入口与处理阶段",
    "",
    "本页从仓库代码生成。运行 `pnpm --dir apps/web docs:sync` 更新，勿手改。部署和验收状态见[开发进度](../development/progress.yaml)。",
    "",
    "## 导航",
    "",
    "页面已接入仅说明有业务入口。实际数据与操作仍受权限、配置和任务状态限制。关联任务指向[开发计划](../development/backlog.yaml)，不代表任务已验收。",
    "",
    "| 分组 | 页面 | 路径 | 状态 | 关联任务 |",
    "|---|---|---|---|---|",
    ...navigation.map(
      ({ group, title, path }) =>
        `| ${group} | ${title} | \`${path}\` | ${navigationAvailable(path) ? "已接入" : "规划占位"} | ${pageTasks[path]?.join("、")} |`,
    ),
    "",
    "## 直播阅读",
    "",
    `- 在播页签按顺序为${readingPanels(false).join("、")}。`,
    `- 确认下播后按顺序为${readingPanels(true).join("、")}。未指定目标且没有有效的已保存选择时默认打开${defaultReadingPanel}。`,
    "",
    "## 提示词工程",
    "",
    "目录仅显示满足接入状态要求的业务模板。真实评测还需处于试用状态并通过服务端授权、样本与预算校验。任务可评测不代表业务自动调用已获授权。",
    "",
    "| 业务模板 | 真实评测任务 | 任务名称 |",
    "|---|---|---|",
    ...Array.from(
      businessTemplates,
      ([code, kind]) => `| ${code} | ${kind ?? "—"} | ${kind ? taskKinds[kind] : "仅离线"} |`,
    ),
    "",
    "## PT-010 下播整场总结",
    "",
    `- 模板编辑分区为${stageOptions.map(([, label]) => label).join("、")}。`,
    `- 离线回放默认选中${defaultEdition}。旧版输入仅在识别后追加${legacyEditions.map(replayLabel).join("或")}。`,
    "",
    "| 请求标识 | 阶段 | 离线回放 | 用途 |",
    "|---|---|---|---|",
    ...summaryProfiles.map(
      ([key, label, , description]) =>
        `| ${key} | ${label} | ${manualEditions.includes(label) ? "可切换" : "自动识别，只读"} | ${description} |`,
    ),
    "",
    "## 任务中心筛选项",
    "",
    "| 分组 | 任务标识 | 名称 |",
    "|---|---|---|",
    ...taskKindGroups.flatMap(({ label, kinds }) =>
      kinds.map((kind) => `| ${label} | ${kind} | ${taskKinds[kind]} |`),
    ),
    "",
  ];
  return lines.join("\n");
}

it("当前入口、阅读页签、模板与任务清单来自实际 Web 定义", () => {
  const expected = renderReference();
  if (process.env.FININTEL_WRITE_WEB_DOCS === "1") writeFileSync(current, expected);
  expect(readFileSync(current, "utf8"), "请运行 pnpm --dir apps/web docs:sync 并复核差异").toBe(
    expected,
  );
});

it("目录中的真实评测均有任务筛选入口，回放阶段与编辑分区各自保持一致", () => {
  const kinds = taskKindGroups.find(({ id }) => id === "prompt")?.kinds ?? [];
  expect([...businessTemplates.values()].filter(Boolean).sort()).toEqual(
    kinds.filter((kind) => kind !== "prompt.test").sort(),
  );
  for (const { kinds } of taskKindGroups)
    for (const kind of kinds) expect(taskKinds[kind]).toBeTruthy();
  for (const [key, kind] of businessTemplates) {
    expect(supportsProvider({ key, integration: "offline" })).toBe(false);
    expect(supportsProvider({ key, integration: "pilot" })).toBe(Boolean(kind));
  }
  expect(supportsProvider({ key: "PT-004", integration: "pilot" })).toBe(false);
  expect(manualEditions).toContain(defaultEdition);
  const labels = summaryProfiles.map(([, label]) => label);
  for (const phase of manualEditions) expect(labels).toContain(phase);
  for (const phase of legacyEditions) expect(labels).not.toContain(phase);
});

it("查询和显示总结要求结束时间、平台离线及收尾中或已结束三项条件齐备", () => {
  const ended = {
    ended_at: "2026-12-01T01:00:00Z",
    platform_state: "OFFLINE",
    session_state: "CLOSED",
  } as const;
  expect(canReadSummary(ended)).toBe(true);
  expect(canReadSummary({ ...ended, session_state: "FINALIZING" })).toBe(true);
  expect(canReadSummary({ ...ended, ended_at: null })).toBe(false);
  expect(canReadSummary({ ...ended, platform_state: "UNKNOWN" })).toBe(false);
  expect(canReadSummary({ ...ended, session_state: "SUSPECT_END" })).toBe(false);
  for (const closed of [true, false]) expect(readingPanels(closed)).toContain(defaultReadingPanel);
});

it("界面规范分别说明模型设置与回放顺序、默认选择和总结阅读行为", () => {
  const ui = ["prompts", "live"].flatMap((name) =>
    readFileSync(resolve(root, `docs/design/ui-ux/${name}.md`), "utf8").split("\n"),
  );
  const labels = summaryProfiles.map(([, label]) => label).join("、");
  const model = ui.find((line) => line.includes("「模型设置」") && line.includes("PT-010"));
  const replay = ui.find((line) => line.includes("「回放阶段」") && line.includes("PT-010"));
  expect(model).toContain(labels);
  expect(replay).toContain(labels);
  expect(replay).toContain("默认选中" + defaultEdition);
  expect(ui.some((line) => line.includes(readingPanels(true).join("、") + "共用搜索栏"))).toBe(
    true,
  );
  const acceptance = readFileSync(resolve(root, "docs/product/PRD.md"), "utf8")
    .split("\n")
    .find((line) => line.startsWith("| AT-005 |"));
  expect(acceptance).toContain("AI 处理进度");
  expect(acceptance).toContain("已登记媒体覆盖率");
  expect(acceptance).toContain("无引用时间");
});
