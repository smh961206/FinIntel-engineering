import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, isProblemError, type ApiSchemas } from "../../api/client";
import { useSession } from "../../session/SessionProvider";

type List = ApiSchemas["LiveBookmarks"];
type Change = ApiSchemas["LiveBookmarkChange"];
const endpoint = "/live-sessions/{session_id}/bookmarks";

async function save(session_id: string, csrf: string, revision: number, body: Change) {
  const { data } = await api.PUT(endpoint, {
    params: {
      path: { session_id },
      header: { "X-CSRF-Token": csrf, "If-Match": '"bookmarks-' + String(revision) + '"' },
    },
    body,
  });
  if (!data) throw new Error("未收到收藏确认");
  return data;
}

async function load(session_id: string, csrf: string, signal: AbortSignal) {
  const { data } = await api.GET(endpoint, { params: { path: { session_id } }, signal });
  if (!data) throw new Error("未收到收藏列表");
  const key = "finintel.live.bookmarks." + session_id;
  let raw: string | null;
  let times: unknown;
  try {
    raw = localStorage.getItem(key);
    if (!raw) return data;
    times = JSON.parse(raw);
    if (!Array.isArray(times) || !times.every((ms) => Number.isSafeInteger(ms) && ms >= 0))
      throw new Error();
  } catch {
    return { ...data, warning: "本机旧收藏无法读取，服务器收藏仍可使用" };
  }
  let result = data;
  // 每批都按刚读取的版本合并。中断后原数组仍在，下次继续，已存在的备注不覆盖。
  for (let i = 0; i < times.length; i += 1000) {
    signal.throwIfAborted();
    result = await save(session_id, csrf, result.revision, {
      action: "merge",
      times: times.slice(i, i + 1000) as number[],
      note: "",
    });
  }
  try {
    if (localStorage.getItem(key) === raw) localStorage.removeItem(key);
  } catch {
    return { ...result, warning: "已合并，未能清除本机旧副本" };
  }
  return result;
}

export function useSyncedBookmarks(session: string, enabled: boolean) {
  const { csrfToken, isCurrentSession } = useSession();
  const client = useQueryClient();
  const queryKey = ["live", session, "bookmarks"];
  const query = useQuery<List & { warning?: string }>({
    queryKey,
    enabled: enabled && !!csrfToken,
    queryFn: ({ signal }) => load(session, csrfToken, signal),
    refetchInterval: 15000,
    refetchOnWindowFocus: "always",
    refetchOnMount: "always",
    retry: false,
  });
  const mutation = useMutation({
    mutationFn: async ({ change, revision }: { change: Change; revision: number }) => {
      await client.cancelQueries({ queryKey });
      if (!isCurrentSession()) throw new Error("会话已失效");
      return save(session, csrfToken, revision, change);
    },
    retry: false,
    onSuccess: async (next) => {
      if (!isCurrentSession()) return;
      await client.cancelQueries({ queryKey });
      if (isCurrentSession())
        client.setQueryData<List>(queryKey, (old) =>
          old && old.revision > next.revision ? old : next,
        );
    },
    onError: () => {
      if (isCurrentSession()) void query.refetch();
    },
  });
  const data = query.data;
  const items = data?.items ?? [];
  async function write(change: Change, revision = data?.revision) {
    if (revision === undefined || mutation.isPending || !enabled) return false;
    try {
      await mutation.mutateAsync({ change, revision });
      return true;
    } catch {
      return false;
    }
  }
  return {
    marks: items.map((item) => item.ms),
    items,
    revision: data?.revision,
    busy: mutation.isPending || !data,
    error: mutation.isError
      ? isProblemError(mutation.error) && [409, 412].includes(mutation.error.status)
        ? "其他设备已更新，请核对最新收藏后重试"
        : "保存未确认，请刷新收藏核对"
      : query.isError
        ? "收藏同步失败，请重试"
        : (data?.warning ?? ""),
    refresh: () => {
      mutation.reset();
      void query.refetch();
    },
    update: (ms: number, remove: boolean) => {
      const existing = items.find((item) => Math.floor(item.ms / 1000) === Math.floor(ms / 1000));
      void write({ action: remove ? "remove" : "add", times: [existing?.ms ?? ms], note: "" });
    },
    note: (ms: number, note: string, revision: number) =>
      write({ action: "note", times: [ms], note }, revision),
  };
}
export type SyncedBookmarks = ReturnType<typeof useSyncedBookmarks>;
