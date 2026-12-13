import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { isProblemError, setProblemListener } from "./client";
import { listTasks } from "./tasks";
import { server } from "../test/server";

describe("typed API client", () => {
  it("normalizes Problem Details and exposes status-specific helpers", async () => {
    server.use(
      http.get("*/api/v1/tasks", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Rate limited",
            status: 429,
            detail: "Try later",
            code: "RATE_LIMITED",
            request_id: "req-1",
            retryable: true,
          },
          {
            status: 429,
            headers: { "Retry-After": "7", "Content-Type": "application/problem+json" },
          },
        ),
      ),
    );

    await expect(listTasks()).rejects.toSatisfy(
      (error: unknown) =>
        isProblemError(error) &&
        error.rateLimited &&
        error.retryAfterSeconds === 7 &&
        error.problem.request_id === "req-1",
    );
  });

  it("notifies the session owner when the server returns 401", async () => {
    const listener = vi.fn();
    setProblemListener(listener);
    server.use(
      http.get("*/api/v1/tasks", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Authentication required",
            status: 401,
            code: "AUTHENTICATION_REQUIRED",
            request_id: "req-2",
            retryable: false,
          },
          { status: 401 },
        ),
      ),
    );

    await expect(listTasks()).rejects.toBeInstanceOf(Error);
    expect(listener).toHaveBeenCalledOnce();
    setProblemListener(null);
  });
});
