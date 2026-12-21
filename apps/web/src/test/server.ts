import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";

import {
  credentialPageFixture,
  healthFixture,
  sessionFixture,
  snapshotFixture,
  taskFixture,
} from "./fixtures";

const credentialErrors: Record<string, string | null> = {
  valid: null,
  expired: "AUTH_EXPIRED",
  missing: "CREDENTIAL_MISSING",
  unreadable: "CREDENTIAL_UNREADABLE",
  revoked: "CREDENTIAL_REVOKED",
  unknown: "AUTH_CHECK_UNKNOWN",
};

export const handlers = [
  http.get("*/api/v1/creators/:creator/live-ai", () =>
    HttpResponse.json({
      revision: 0,
      custom: null,
      global_policy: {
        revision: 0,
        settings: {
          asr: false,
          correction: false,
          reading: false,
          timeline: false,
          summary: false,
          session_cny: "0",
          day_cny: "0",
          month_cny: "0",
        },
      },
    }),
  ),
  http.get("*/api/v1/external-services", () => HttpResponse.json({}, { status: 503 })),
  http.get("*/api/v1/prompts", () => HttpResponse.json({ items: [], next_cursor: null })),
  http.get("*/api/v1/live-sessions/:session/playback", ({ params }) =>
    HttpResponse.json({ session_id: params.session, items: [] }),
  ),
  http.get("*/api/v1/auth-sessions/verification", () => HttpResponse.json(null)),
  http.get("*/api/v1/live-sessions", () => HttpResponse.json({ items: [], next_cursor: null })),
  http.get("*/api/v1/live-monitors", () => HttpResponse.json({ items: [] })),
  http.get("*/api/v1/session", () => HttpResponse.json(sessionFixture)),
  http.get("*/api/v1/health", () => HttpResponse.json(healthFixture)),
  http.get("*/api/v1/snapshot", () => HttpResponse.json(snapshotFixture)),
  http.get("*/api/v1/fake/credentials", () => HttpResponse.json(credentialPageFixture)),
  http.post("*/api/v1/fake/credentials/:platform", async ({ params, request }) => {
    const platform = String(params.platform);
    const body = (await request.json()) as { state: string };
    const existing = credentialPageFixture.items.find((item) => item.platform === platform);
    if (existing === undefined) {
      return HttpResponse.json(
        {
          type: "about:blank",
          title: "Not found",
          status: 404,
          code: "NOT_FOUND",
          request_id: "test-request",
          retryable: false,
        },
        { status: 404 },
      );
    }
    return HttpResponse.json({
      ...existing,
      state: body.state,
      checked_at: "2026-12-14T01:00:00Z",
      display_name: body.state === "missing" ? null : existing.display_name,
      reusable: body.state === "valid",
      requires_scan: ["expired", "missing", "unreadable"].includes(body.state),
      error_code: credentialErrors[body.state] ?? null,
    });
  }),
  http.get("*/api/v1/tasks", () =>
    HttpResponse.json({
      items: [taskFixture],
      next_cursor: null,
    }),
  ),
];

export const server = setupServer(...handlers);
