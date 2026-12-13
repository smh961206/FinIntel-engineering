import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";

import { healthFixture, sessionFixture, snapshotFixture, taskFixture } from "./fixtures";

export const handlers = [
  http.get("*/api/v1/session", () => HttpResponse.json(sessionFixture)),
  http.get("*/api/v1/health", () => HttpResponse.json(healthFixture)),
  http.get("*/api/v1/snapshot", () => HttpResponse.json(snapshotFixture)),
  http.get("*/api/v1/tasks", () =>
    HttpResponse.json({
      items: [taskFixture],
      next_cursor: null,
    }),
  ),
];

export const server = setupServer(...handlers);
