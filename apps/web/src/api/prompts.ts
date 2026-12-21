import { newIdempotencyKey } from "../lib/utils";
import { api, type ApiSchemas, writeHeaders } from "./client";

export type PromptTemplate = ApiSchemas["Template"];
export type PromptVersion = ApiSchemas["PromptVersion"];
export type PromptPreview = ApiSchemas["PromptPreview"];

function required<T>(data: T | undefined): T {
  if (!data) throw new Error("提示词服务未返回数据");
  return data;
}

export async function listPrompts(signal: AbortSignal) {
  const items: PromptTemplate[] = [];
  let cursor: string | undefined;
  do {
    const page = required(
      (
        await api.GET("/prompts", {
          params: { query: { limit: 100, ...(cursor ? { cursor } : {}) } },
          signal,
        })
      ).data,
    );
    items.push(...page.items);
    cursor = page.next_cursor ?? undefined;
  } while (cursor);
  return items;
}

export async function listPromptVersions(
  id: string,
  cursor: string | undefined,
  signal: AbortSignal,
  discardedOnly = false,
) {
  return required(
    (
      await api.GET("/prompts/{id}/versions", {
        params: {
          path: { id },
          query: {
            limit: 10,
            ...(cursor ? { cursor } : {}),
            ...(discardedOnly ? { discarded_only: true } : {}),
          },
        },
        signal,
      })
    ).data,
  );
}

export async function readPromptVersion(id: string, signal: AbortSignal) {
  return required(
    (
      await api.GET("/prompt-versions/{id}", {
        params: { path: { id } },
        signal,
      })
    ).data,
  );
}

export async function savePromptDraft(
  id: string,
  body: ApiSchemas["PromptWrite"],
  csrf: string,
  key: string,
) {
  return required(
    (
      await api.POST("/prompts/{id}/versions", {
        params: { path: { id }, header: writeHeaders(csrf, key) },
        body,
      })
    ).data,
  );
}

export async function previewPrompt(
  id: string,
  body: ApiSchemas["PromptPreviewWrite"],
  csrf: string,
) {
  return required(
    (
      await api.POST("/prompts/{id}/preview", {
        params: { path: { id }, header: writeHeaders(csrf, newIdempotencyKey()) },
        body,
      })
    ).data,
  );
}

export type PromptReview = ApiSchemas["PromptReview"];
export type PromptReviewSide = ApiSchemas["PromptReviewSide"];

export async function listPromptTests(id: string, signal: AbortSignal) {
  return required(
    (
      await api.GET("/prompts/{id}/tests", {
        params: { path: { id } },
        signal,
      })
    ).data,
  );
}

export async function listPromptSamples(id: string, taskCode: string, signal: AbortSignal) {
  return required(
    (
      await api.GET("/prompts/{id}/samples", {
        params: { path: { id }, query: { task_code: taskCode } },
        signal,
      })
    ).data,
  );
}

export async function listPromptRuns(id: string, signal: AbortSignal) {
  return required(
    (
      await api.GET("/prompts/{id}/runs", {
        params: { path: { id }, query: { limit: 50 } },
        signal,
      })
    ).data,
  );
}

export async function testPrompt(
  id: string,
  body: ApiSchemas["PromptTest"],
  csrf: string,
  key: string,
) {
  return required(
    (
      await api.POST("/prompts/{id}/test", {
        params: { path: { id }, header: writeHeaders(csrf, key) },
        body,
      })
    ).data,
  );
}

export async function discardPromptDraft(
  version: PromptVersion,
  body: ApiSchemas["PromptDiscardWrite"],
  csrf: string,
  key: string,
) {
  return required(
    (
      await api.POST("/prompt-versions/{id}/discard", {
        params: {
          path: { id: version.id },
          header: { ...writeHeaders(csrf, key), "If-Match": version.etag },
        },
        body,
      })
    ).data,
  );
}

export async function publishPrompt(
  version: PromptVersion,
  body: ApiSchemas["PromptReleaseWrite"],
  csrf: string,
  key: string,
) {
  return required(
    (
      await api.POST("/prompt-versions/{id}/publish", {
        params: {
          path: { id: version.id },
          header: { ...writeHeaders(csrf, key), "If-Match": version.etag },
        },
        body,
      })
    ).data,
  );
}

export async function rollbackPrompt(
  version: PromptVersion,
  body: ApiSchemas["PromptRollbackWrite"],
  csrf: string,
  key: string,
) {
  return required(
    (
      await api.POST("/prompt-versions/{id}/rollback", {
        params: {
          path: { id: version.id },
          header: { ...writeHeaders(csrf, key), "If-Match": version.etag },
        },
        body,
      })
    ).data,
  );
}

export async function listSummaryHistory(id: string, contentId: string, signal: AbortSignal) {
  return required(
    (
      await api.GET("/prompts/{id}/summary-history", {
        params: { path: { id }, query: { content_id: contentId } },
        signal,
      })
    ).data,
  );
}
