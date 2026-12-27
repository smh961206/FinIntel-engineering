import { QueryClient, QueryObserver, type QueryKey } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";

import { ProblemError } from "./client";
import { createQueryCache } from "./queryCache";

function createClient() {
  return new QueryClient({
    queryCache: createQueryCache(),
    defaultOptions: { queries: { retry: false } },
  });
}

async function fail(client: QueryClient, queryKey: QueryKey, status: number) {
  const error = new ProblemError(
    {
      type: "about:blank",
      title: "读取失败",
      status,
      code: `HTTP_${status}`,
      request_id: "test",
      retryable: false,
    },
    null,
  );
  await expect(client.query({ queryKey, queryFn: () => Promise.reject(error) })).rejects.toBe(
    error,
  );
}

describe("任务列表失权与调用记录失效", () => {
  it.each([401, 403])("任务列表 %i 后取消其他订阅中的请求并保留手动重试", async (status) => {
    const client = createClient();
    const list = ["tasks", "list", "RUNNING"];
    const search = ["tasks", "list", "command-search", { q: "搜索" }];
    const overview = ["tasks", "list", "overview", "active"];
    const detail = ["task", "42"];
    for (const key of [list, search, overview, detail]) client.setQueryData(key, "旧数据");
    const observer = new QueryObserver(client, {
      queryKey: list,
      queryFn: () => Promise.resolve("已恢复"),
      staleTime: Infinity,
    });
    const unsubscribe = observer.subscribe(() => undefined);
    try {
      let finish: (data: string) => void = () => undefined;
      const late = new Promise<string>((resolve) => {
        finish = resolve;
      });
      const pending = client.query({ queryKey: list, queryFn: () => late }).catch(() => undefined);
      expect(observer.getCurrentResult().isFetching).toBe(true);
      await fail(client, search, status);
      finish("迟到的旧数据");
      await pending;
      expect(observer.getCurrentResult()).toMatchObject({
        data: undefined,
        isError: true,
        isFetching: false,
        error: { status },
      });
      expect(client.getQueryData(search)).toBeUndefined();
      expect(client.getQueryData(overview)).toBeUndefined();
      expect(client.getQueryData(detail)).toBe("旧数据");
      expect((await observer.refetch()).data).toBe("已恢复");
    } finally {
      unsubscribe();
      client.clear();
    }
  });

  it("详情、调用和用量 404 只清当前查询，后续网络错误不恢复旧记录", async () => {
    const client = createClient();
    const detail = ["task", "42"];
    const calls = ["task", "42", "trace", "calls"];
    const usage = ["external-services", "usage", "task:42", { q: "42" }];
    const kept = [
      ["tasks", "list", "RUNNING"],
      ["task", "43", "trace", "calls"],
      ["task", "42", "trace", "related"],
      ["external-services", "usage", "task:43", { q: "43" }],
      ["external-services"],
    ];
    for (const key of [detail, calls, usage, ...kept]) client.setQueryData(key, "旧数据");
    for (const key of [detail, calls, usage]) {
      await fail(client, key, 404);
      await fail(client, key, 503);
      expect(client.getQueryData(key)).toBeUndefined();
    }
    await fail(client, ["task", "42"], 403);
    for (const key of kept) expect(client.getQueryData(key)).toBe("旧数据");
    client.clear();
  });
});
