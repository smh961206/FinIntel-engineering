import { api, type ApiSchemas } from "./client";

export type Session = ApiSchemas["Session"];
export type Health = ApiSchemas["Health"];
export type Snapshot = ApiSchemas["Snapshot"];

export async function getSession(signal?: AbortSignal): Promise<Session> {
  const { data } = await api.GET("/session", { signal: signal ?? null });
  if (data === undefined) {
    throw new Error("session response was empty");
  }
  return data;
}

export async function login(password: string, csrfToken: string): Promise<Session> {
  const { data } = await api.POST("/session/login", {
    body: { password },
    params: { header: { "X-CSRF-Token": csrfToken } },
  });
  if (data === undefined) {
    throw new Error("login response was empty");
  }
  return data;
}

export async function logout(csrfToken: string, idempotencyKey: string): Promise<void> {
  await api.POST("/session/logout", {
    params: {
      header: {
        "X-CSRF-Token": csrfToken,
        "Idempotency-Key": idempotencyKey,
      },
    },
  });
}

export async function getHealth(signal?: AbortSignal): Promise<Health> {
  const { data } = await api.GET("/health", { signal: signal ?? null });
  if (data === undefined) {
    throw new Error("health response was empty");
  }
  return data;
}

export async function getSnapshot(signal?: AbortSignal): Promise<Snapshot> {
  const { data } = await api.GET("/snapshot", { signal: signal ?? null });
  if (data === undefined) {
    throw new Error("snapshot response was empty");
  }
  return data;
}

export function runtimeMode(health: Health): string | null {
  const runtime = health.components.find((component) => component.name === "runtime");
  if (runtime === undefined) {
    return null;
  }
  const [mode] = runtime.status.split(",");
  return mode?.startsWith("mode:") ? mode.slice("mode:".length) : null;
}
