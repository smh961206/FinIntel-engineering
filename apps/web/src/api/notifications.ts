import { newIdempotencyKey } from "../lib/utils";
import { api, type ApiSchemas, isProblemError, writeHeaders } from "./client";
import type { operations } from "./schema";

export type Notice = ApiSchemas["Notification"];
export type NoticeFilter = NonNullable<
  NonNullable<operations["listNotifications"]["parameters"]["query"]>["filter"]
>;

export async function getNotificationHealth(signal: AbortSignal) {
  const { data } = await api.GET("/notifications/health", {
    signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
  });
  if (!data) throw new Error("业务巡检状态不可用");
  return data;
}

export async function listNotifications(
  filter: NoticeFilter,
  cursor: string | null,
  limit: number,
  signal: AbortSignal,
) {
  const { data } = await api.GET("/notifications", {
    params: { query: { filter, limit, ...(cursor && { cursor }) } },
    signal,
  });
  if (!data) throw new Error("通知列表不可用");
  return { ...data, total_count: data.total };
}

export async function getNotification(id: string, signal: AbortSignal) {
  const { data } = await api.GET("/notifications/{id}", { params: { path: { id } }, signal });
  if (data?.id !== id) throw new Error("通知详情不匹配");
  return data;
}

export async function toggleNotificationRead(item: Notice, csrf: string) {
  const { data } = await api.POST(
    item.read_at ? "/notifications/{id}/unread" : "/notifications/{id}/read",
    {
      params: {
        path: { id: item.id },
        header: {
          "If-Match": `"notification-revision-${item.revision}"`,
          "X-CSRF-Token": csrf,
          "Idempotency-Key": newIdempotencyKey(),
        },
      },
      signal: AbortSignal.timeout(10000),
    },
  );
  if (!data?.ok) throw new Error("未确认通知状态");
}

export type NoticeBatch = ApiSchemas["NotificationReadBatch"];
export type NoticeBatchRequest = ApiSchemas["NotificationReadBatchRequest"];

export type ReadCommand = {
  key: string;
  request: NoticeBatchRequest;
  step: "start" | "check" | "resume";
  frozen?: NoticeBatch;
};

// 首次核实也可能断网。人工再次核实时沿用已知的批次编号和总数。
export class NoticeReadError extends Error {
  constructor(
    readonly command: ReadCommand,
    cause: unknown,
  ) {
    super("通知已读结果未确认", { cause });
  }
}

const noticeUuid = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i;

function verifyReceipt(data: NoticeBatch | undefined, { request, frozen }: ReadCommand) {
  if (
    !data ||
    !noticeUuid.test(data.batch_id) ||
    data.mode !== request.mode ||
    data.filter !== request.filter ||
    (frozen && (data.batch_id !== frozen.batch_id || data.total !== frozen.total)) ||
    ![data.total, data.updated, data.already_read].every(
      (n) => Number.isSafeInteger(n) && n >= 0,
    ) ||
    !Array.isArray(data.skipped_ids) ||
    data.skipped_ids.some((id) => !noticeUuid.test(id)) ||
    new Set(data.skipped_ids).size !== data.skipped_ids.length ||
    (request.mode === "selected" &&
      (data.total !== request.items.length ||
        data.skipped_ids.some((id) => !request.items.some((item) => item.id === id)))) ||
    !["prepared", "applied"].includes(data.status) ||
    (data.status === "applied" &&
      data.total !== data.updated + data.already_read + data.skipped_ids.length)
  )
    throw new Error("通知已读回执与本次操作不符");
  return data;
}

async function readReceipt(command: ReadCommand) {
  const { data } = await api.GET("/notifications/read-batches/receipt", {
    params: { header: { "Idempotency-Key": command.key } },
    cache: "no-store",
    signal: AbortSignal.timeout(10000),
  });
  return verifyReceipt(data, command);
}

export async function markNotificationsRead(
  command: ReadCommand,
  csrf: string,
  canApply: () => boolean,
  isCurrentSession: () => boolean,
) {
  if (!isCurrentSession()) throw new Error("当前会话已失效");
  if (command.step === "check") return readReceipt(command);
  const header = writeHeaders(csrf, command.key);
  let frozen = command.frozen;
  try {
    if (command.step === "start") {
      const { data } = await api.POST("/notifications/read-batches/prepare", {
        params: { header },
        body: command.request,
        signal: AbortSignal.timeout(10000),
      });
      frozen = verifyReceipt(data, command);
    }
    if (!frozen) throw new Error("未取得已读范围");
    // 冻结期间可能退出登录、翻页、失权或收到新版本。不能替用户继续提交旧选择。
    if (frozen.status === "applied" || !isCurrentSession() || !canApply()) return frozen;
    const { data } = await api.POST("/notifications/read-batches/{id}/apply", {
      params: { header, path: { id: frozen.batch_id } },
      signal: AbortSignal.timeout(10000),
    });
    return verifyReceipt(data, { ...command, frozen });
  } catch (error) {
    const original = frozen ? { ...command, frozen } : command;
    if (
      !isCurrentSession() ||
      (isProblemError(error) && error.status < 500 && error.status !== 408)
    )
      throw new NoticeReadError(original, error);
    // 响应丢失只查回执。即使仍为 prepared，也由用户决定是否继续原批次。
    try {
      return await readReceipt(original);
    } catch (cause) {
      throw new NoticeReadError(original, cause);
    }
  }
}
