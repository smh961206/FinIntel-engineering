import type { TabViewState } from "./layoutStore";

// 只登记非敏感的编辑副本。服务凭据和授权信息禁止写入标签存储。
const keys = [
  "prompt-editor",
  "glossary-copy",
  "external-service-policy-draft",
  "live-ai-draft",
] as const;

export function pendingDrafts(view?: TabViewState) {
  return keys.filter((key) => {
    const raw = view?.values[key];
    if (!raw || raw === "null") return false;
    if (key !== "glossary-copy") return true;
    try {
      const copy: unknown = JSON.parse(raw);
      return typeof copy === "object" && copy !== null && "dirty" in copy && copy.dirty === true;
    } catch {
      return false;
    }
  });
}
