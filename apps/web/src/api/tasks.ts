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

export interface TaskListQuery {
  state?: Task["state"];
  q?: string;
  cursor?: string;
  limit?: number;
  signal?: AbortSignal;
}

export async function listTasks(query: TaskListQuery = {}): Promise<TaskPage> {
  const params: { limit: number; state?: Task["state"]; q?: string; cursor?: string } = {
    limit: query.limit ?? 25,
  };
  if (query.state !== undefined) {
    params.state = query.state;
  }
  if (query.cursor !== undefined) {
    params.cursor = query.cursor;
  }
  if (query.q) {
    params.q = query.q;
  }
  const { data } = await api.GET("/tasks", {
    params: { query: params },
    signal: query.signal ?? null,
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
