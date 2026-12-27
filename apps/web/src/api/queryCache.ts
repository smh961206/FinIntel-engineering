import { QueryCache } from "@tanstack/react-query";

import { isProblemError } from "./client";

export function createQueryCache(): QueryCache {
  const cache = new QueryCache({
    onError(error, query) {
      if (!isProblemError(error)) return;
      const [resource, scope, section, kind] = query.queryKey;
      // 单条资源或指定范围已不存在时，只清掉本次查询，避免后续网络错误恢复旧数据。
      const missing =
        error.status === 404 &&
        ((resource === "live" && (scope === "detail" || section === "playback")) ||
          (resource === "task" &&
            (query.queryKey.length === 2 || (section === "trace" && kind === "calls"))) ||
          (resource === "external-services" && scope === "usage"));
      if (!error.unauthenticated && !error.forbidden && !missing) return;
      // 明确拒绝读取后，丢弃旧内容和续页标记，保留错误与手动重试入口。
      query.setState({ data: undefined, dataUpdatedAt: 0, fetchMeta: null });
      if (missing || (scope !== "list" && scope !== "usage")) return;
      // 总览、任务中心和全局搜索共用任务列表权限，可能同时在读，也可能暂停观察。
      const taskList = resource === "tasks" && scope === "list";
      for (const sibling of cache.findAll({
        queryKey: [resource, scope],
        type: taskList ? "all" : "inactive",
      })) {
        if (sibling === query) continue;
        if (!taskList || sibling.getObserversCount() === 0) {
          cache.remove(sibling);
          continue;
        }
        // 保留已有订阅，阻止旧请求稍后回填。失权期间不主动触发另一轮查询。
        void sibling.cancel({ silent: true });
        sibling.setState({
          data: undefined,
          dataUpdatedAt: 0,
          fetchMeta: null,
          fetchStatus: "idle",
          status: "error",
          error,
          errorUpdatedAt: Date.now(),
          isInvalidated: true,
        });
      }
      if (resource === "notifications") {
        for (const detail of cache.findAll({ queryKey: [resource, "detail"] })) {
          cache.remove(detail);
        }
      }
    },
  });
  return cache;
}
