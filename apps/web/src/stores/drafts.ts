import type { TabViewState } from "./layoutStore";

// 只登记非敏感的编辑副本。服务凭据和授权信息禁止写入标签存储。
const keys = ["prompt-editor", "glossary-copy", "external-service-policy-draft"] as const;

export function pendingDrafts(view?: TabViewState) {
  const registered = keys.filter((key) => {
    const raw = view?.values[key];
    if (!raw || raw === "null") return false;
    if (key === "prompt-editor") return true;
    try {
      const copy: unknown = JSON.parse(raw);
      if (typeof copy !== "object" || copy === null) return false;
      if ("dirty" in copy) return copy.dirty === true;
      return key === "external-service-policy-draft";
    } catch {
      return false;
    }
  });
  const glossaryCopies = Object.keys(view?.values ?? {}).filter((key) => {
    if (!key.startsWith("glossary-copy:")) return false;
    const raw = view?.values[key];
    if (!raw || raw === "null") return false;
    try {
      const copy: unknown = JSON.parse(raw);
      return typeof copy === "object" && copy !== null && "dirty" in copy && copy.dirty === true;
    } catch {
      return false;
    }
  });
  const parameters = Object.keys(view?.values ?? {}).filter((key) => {
    if (!key.startsWith("prompt-scene-route-") && !key.startsWith("service-runtime-draft:"))
      return false;
    const raw = view?.values[key];
    return !!raw && raw !== "null";
  });
  return [...registered, ...glossaryCopies, ...parameters];
}
