import { newIdempotencyKey } from "../lib/utils";
import { api, type ApiSchemas } from "./client";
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
