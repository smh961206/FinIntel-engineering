export const usagePurposes = {
  business: "业务调用",
  evaluation: "评测调用",
  unclassified: "用途未确认",
};

export function cacheUsage(hit: number | null | undefined, miss: number | null | undefined) {
  if (hit == null && miss == null) return "缓存用量未记录";
  return (
    "缓存命中 " +
    (hit?.toLocaleString("zh-CN") ?? "未知") +
    " · 未命中 " +
    (miss?.toLocaleString("zh-CN") ?? "未知") +
    " Token"
  );
}
