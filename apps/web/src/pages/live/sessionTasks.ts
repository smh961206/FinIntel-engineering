// 地址保存来源计数，服务端继续使用任务搜索，不新增业务状态。
export const liveMetrics = {
  pending: "直播积压",
  retries: "直播重试",
  recovered: "直播已恢复",
  history: "直播历史异常",
  unresolved: "直播未恢复失败",
  reconciling: "直播待对账",
} as const;
export type LiveMetric = keyof typeof liveMetrics;

export function sessionTasksHref(
  sessionId: string,
  options: {
    metric?: LiveMetric;
    kind?: string;
    state?: string;
    unrecovered?: boolean;
    sequence?: number;
  } = {},
) {
  const params = new URLSearchParams();
  params.set("live_session_id", sessionId);
  if (options.kind) params.set("kind", options.kind);
  if (options.metric) params.set("metric", options.metric);
  if (options.state) params.set("state", options.state);
  if (options.unrecovered) params.set("unrecovered", "1");
  if (options.sequence !== undefined) params.set("sequence", String(options.sequence));
  return "/tasks?" + params.toString();
}

// 服务端的转写分片 JSON 查询用 PostgreSQL INTEGER 绑定序号。
export const maxTaskSequence = 2_147_483_647;

export function readSequenceFilter(value: string | null) {
  if (!value || !/^\d+$/.test(value)) return null;
  const sequence = Number(value);
  return Number.isSafeInteger(sequence) && sequence <= maxTaskSequence ? sequence : null;
}

export function sliceLabel(sequence: number) {
  return "分片 #" + String(sequence);
}

export function readSessionFilter(value: string | null) {
  return value && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value)
    ? value
    : "";
}
