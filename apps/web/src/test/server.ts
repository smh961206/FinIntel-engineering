import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";

import {
  credentialPageFixture,
  deepSeekCredentialFixture,
  externalServicesFixture,
  financialCredentialsFixture,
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
  http.get("*/api/v1/external-services", () => HttpResponse.json(externalServicesFixture)),
  http.get("*/api/v1/external-services/runtime-config", () => HttpResponse.json([])),
  http.get("*/api/v1/external-services/versions", () =>
    HttpResponse.json({ items: [externalServicesFixture.published] }),
  ),
  http.get("*/api/v1/external-services/usage", () => HttpResponse.json({}, { status: 503 })),
  http.get("*/api/v1/external-services/deepseek-credential", () =>
    HttpResponse.json(deepSeekCredentialFixture),
  ),
  http.get("*/api/v1/external-services/financial-credentials", () =>
    HttpResponse.json(financialCredentialsFixture),
  ),
  http.get("*/api/v1/prompts", () => HttpResponse.json({ items: [], next_cursor: null })),
  http.get("*/api/v1/live-sessions/:session/bookmarks", () =>
    HttpResponse.json({ revision: 0, items: [] }),
  ),
  http.get("*/api/v1/live-sessions/:session/playback", ({ params }) =>
    HttpResponse.json({ session_id: params.session, items: [] }),
  ),
  http.get("*/api/v1/auth-sessions/verification", () => HttpResponse.json(null)),
  http.get("*/api/v1/live-sessions", () => HttpResponse.json({ items: [], next_cursor: null })),
  http.get("*/api/v1/live-monitors", () => HttpResponse.json({ items: [] })),
  http.get("*/api/v1/creators", () =>
    HttpResponse.json({ items: [], accounts: [], next_cursor: null, total_count: 0 }),
  ),
  http.get("*/api/v1/session", () => HttpResponse.json(sessionFixture)),
  http.get("*/api/v1/health", () => HttpResponse.json(healthFixture)),
  http.get("*/api/v1/notifications/health", () =>
    HttpResponse.json({
      status: "ok",
      active: 0,
      critical: 0,
      unread: 0,
      checked_at: new Date().toISOString(),
    }),
  ),
  http.get("*/api/v1/notifications", () =>
    HttpResponse.json({ items: [], total: 0, next_cursor: null }),
  ),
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
  http.get("*/api/v1/tasks", ({ request }) =>
    HttpResponse.json({
      ...(new URL(request.url).searchParams.get("focus") === "attention"
        ? { items: [], total_count: 0, summary: { active: 1, attention: 0 } }
        : { items: [taskFixture] }),
      next_cursor: null,
    }),
  ),
];

export const server = setupServer(...handlers);
