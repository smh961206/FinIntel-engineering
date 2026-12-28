import type { PromptTemplate } from "../api/prompts";

// 目录覆盖业务模板。只接入离线回放的模板将评测任务设为 null，不能因可见就开放真实调用。
export const businessTemplates = new Map<string, string | null>([
  ["PT-025", "prompt.test.correction"],
  ["PT-026", "prompt.test.reading"],
  ["PT-003", "prompt.test.topics"],
  ["PT-010", "prompt.test.summary"],
  ["PT-027", "prompt.test.partial_report"],
]);

export const promptGroups: PromptTemplate["integration"][] = ["pilot", "offline"];
export function inPromptCatalog(item: PromptTemplate) {
  return businessTemplates.has(item.key) && promptGroups.includes(item.integration);
}

export function supportsProvider(task?: Pick<PromptTemplate, "integration" | "key">) {
  return task?.integration === "pilot" && !!businessTemplates.get(task.key);
}
