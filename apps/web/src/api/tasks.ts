import type { operations } from "./schema";
import { api, type ApiSchemas, writeHeaders } from "./client";
import { newIdempotencyKey } from "../lib/utils";

export type Task = ApiSchemas["Task"];
export type TaskPage = ApiSchemas["TaskPage"];
export type Attempt = ApiSchemas["Attempt"];
export type AttemptPage = ApiSchemas["AttemptPage"];
export type Rerun = ApiSchemas["Rerun"];
export type FakeTaskWrite = ApiSchemas["FakeTaskWrite"];
export type FakeTaskAccepted = ApiSchemas["FakeTaskAccepted"];
export type FakeAITaskWrite = ApiSchemas["FakeAITaskWrite"];

export type TaskListQuery = NonNullable<operations["listTasks"]["parameters"]["query"]> & {
  signal?: AbortSignal;
};

export async function listTasks({ signal, ...query }: TaskListQuery = {}): Promise<TaskPage> {
  const { data } = await api.GET("/tasks", {
    params: { query: { limit: 25, ...query } },
    signal: signal ?? null,
  });
  if (data === undefined) {
    throw new Error("task list response was empty");
  }
  return data;
}

export async function getTask(taskId: string, signal?: AbortSignal): Promise<Task> {
  const { data } = await api.GET("/tasks/{id}", {
    params: { path: { id: taskId } },
    signal: signal ?? null,
  });
  if (data === undefined) {
    throw new Error("task response was empty");
  }
  return data;
}

export async function listAttempts(
  taskId: string,
  signal?: AbortSignal,
  cursor?: string | null,
): Promise<AttemptPage> {
  const { data } = await api.GET("/tasks/{id}/attempts", {
    params: { path: { id: taskId }, query: { limit: 25, ...(cursor ? { cursor } : {}) } },
    signal: signal ?? null,
  });
  if (data === undefined) {
    throw new Error("attempt response was empty");
  }
  return data;
}

export async function createFakeTask(
  csrfToken: string,
  body: FakeTaskWrite,
): Promise<FakeTaskAccepted> {
  const { data } = await api.POST("/fake/tasks", {
    body,
    params: {
      header: writeHeaders(csrfToken, newIdempotencyKey()),
    },
  });
  if (data === undefined) {
    throw new Error("fake task response was empty");
  }
  return data;
}

export async function createFakeAITask(
  csrfToken: string,
  body: FakeAITaskWrite,
): Promise<FakeTaskAccepted> {
  const { data } = await api.POST("/fake/ai-tasks", {
    body,
    params: {
      header: writeHeaders(csrfToken, newIdempotencyKey()),
    },
  });
  if (data === undefined) {
    throw new Error("fake AI task response was empty");
  }
  return data;
}

export async function pauseTask(taskId: string, csrfToken: string): Promise<void> {
  await api.POST("/tasks/{id}/pause", {
    params: {
      path: { id: taskId },
      header: writeHeaders(csrfToken, newIdempotencyKey()),
    },
  });
}

export async function resumeTask(taskId: string, csrfToken: string): Promise<Task> {
  const { data } = await api.POST("/tasks/{id}/resume", {
    params: {
      path: { id: taskId },
      header: writeHeaders(csrfToken, newIdempotencyKey()),
    },
  });
  if (data === undefined) {
    throw new Error("resume response was empty");
  }
  return data;
}

export async function cancelTask(taskId: string, csrfToken: string): Promise<void> {
  await api.POST("/tasks/{id}/cancel", {
    params: {
      path: { id: taskId },
      header: writeHeaders(csrfToken, newIdempotencyKey()),
    },
  });
}

export async function rerunTask(
  taskId: string,
  csrfToken: string,
  body: Rerun,
): Promise<ApiSchemas["Accepted"]> {
  const { data } = await api.POST("/tasks/{id}/rerun", {
    params: {
      path: { id: taskId },
      header: writeHeaders(csrfToken, newIdempotencyKey()),
    },
    body,
  });
  if (data === undefined) {
    throw new Error("rerun response was empty");
  }
  return data;
}

export type TraceSection = operations["getTaskTrace"]["parameters"]["query"]["section"];
export const tracePageSize = 10;

export async function getTaskTrace(
  id: string,
  section: TraceSection,
  cursor: string | null,
  signal: AbortSignal,
) {
  const { data } = await api.GET("/tasks/{id}/trace", {
    params: {
      path: { id },
      query: { section, limit: tracePageSize, ...(cursor ? { cursor } : {}) },
    },
    signal,
  });
  if (!data) throw new Error("未返回任务追溯记录");
  return data;
}

export async function reviewTaskException(
  id: string,
  archived: boolean,
  tag: string,
  csrfToken: string,
) {
  await api.PUT("/tasks/{id}/exception-review", {
    params: { path: { id }, header: { "If-Match": tag, "X-CSRF-Token": csrfToken } },
    body: { archived },
  });
}
