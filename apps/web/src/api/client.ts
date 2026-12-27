import createClient, { type Middleware } from "openapi-fetch";

import type { components, paths } from "./schema";

export type ApiSchemas = components["schemas"];
export type Problem = ApiSchemas["Problem"];

type ProblemListener = (problem: ProblemError) => void;
type ProblemOwner = { notify: ProblemListener; generation: () => number };

let problemOwner: ProblemOwner | null = null;
const requestOwners = new WeakMap<Request, { owner: ProblemOwner; generation: number }>();

export function setProblemListener(
  listener: ProblemListener | null,
  generation: () => number = () => 0,
): void {
  problemOwner = listener ? { notify: listener, generation } : null;
}

export class ProblemError extends Error {
  readonly problem: Problem;
  readonly status: number;
  readonly retryAfterSeconds: number | null;

  constructor(problem: Problem, retryAfter: string | null) {
    super(problem.detail ?? problem.title);
    this.name = "ProblemError";
    this.problem = problem;
    this.status = problem.status;
    this.retryAfterSeconds =
      retryAfter !== null && /^\d+$/.test(retryAfter) ? Number(retryAfter) : null;
  }

  get forbidden(): boolean {
    return this.status === 403;
  }

  get unauthenticated(): boolean {
    return this.status === 401;
  }

  get conflict(): boolean {
    return this.status === 409;
  }

  get preconditionFailed(): boolean {
    return this.status === 412;
  }

  get validationFailed(): boolean {
    return this.status === 422;
  }

  get rateLimited(): boolean {
    return this.status === 429;
  }

  get unavailable(): boolean {
    return this.status === 503;
  }
}

async function parseProblem(response: Response): Promise<ProblemError> {
  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  const candidate = isRecord(payload) ? payload : {};
  const requestId = typeof candidate.request_id === "string" ? candidate.request_id : "unknown";
  const problem: Problem = {
    type: typeof candidate.type === "string" ? candidate.type : "about:blank",
    title: typeof candidate.title === "string" ? candidate.title : response.statusText,
    status: response.status,
    code: typeof candidate.code === "string" ? candidate.code : `HTTP_${response.status}`,
    request_id: requestId,
    retryable:
      typeof candidate.retryable === "boolean"
        ? candidate.retryable
        : response.status === 429 || response.status === 503,
  };
  if (typeof candidate.detail === "string") {
    problem.detail = candidate.detail;
  }
  if (Array.isArray(candidate.field_errors)) {
    problem.field_errors = candidate.field_errors.filter(
      (item): item is { field: string; message: string } =>
        isRecord(item) && typeof item.field === "string" && typeof item.message === "string",
    );
  }
  return new ProblemError(problem, response.headers.get("Retry-After"));
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

const problemMiddleware: Middleware = {
  onRequest({ request }) {
    if (problemOwner) {
      requestOwners.set(request, { owner: problemOwner, generation: problemOwner.generation() });
    }
  },
  async onResponse({ request, response }) {
    if (!response.ok) {
      const problem = await parseProblem(response.clone());
      // 原调用始终收到错误。只有发起请求的工作区和会话仍有效时才通知全局监听器。
      const source = requestOwners.get(request);
      if (
        source &&
        source.owner === problemOwner &&
        source.generation === problemOwner.generation()
      ) {
        problemOwner.notify(problem);
      }
      throw problem;
    }
  },
};

export const api = createClient<paths>({
  baseUrl: new URL("/api/v1", window.location.origin).toString(),
  credentials: "same-origin",
  fetch: (request) => globalThis.fetch(request),
});

api.use(problemMiddleware);

export function writeHeaders(
  csrfToken: string,
  idempotencyKey: string,
  etag?: string,
): { "X-CSRF-Token": string; "Idempotency-Key": string } & Record<string, string> {
  const headers: { "X-CSRF-Token": string; "Idempotency-Key": string } & Record<string, string> = {
    "X-CSRF-Token": csrfToken,
    "Idempotency-Key": idempotencyKey,
  };
  if (etag !== undefined) {
    headers["If-Match"] = etag;
  }
  return headers;
}

export function isProblemError(error: unknown): error is ProblemError {
  return error instanceof ProblemError;
}
