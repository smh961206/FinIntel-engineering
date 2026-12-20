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
) {
  return required(
    (
      await api.GET("/prompts/{id}/versions", {
        params: { path: { id }, query: { limit: 50, ...(cursor ? { cursor } : {}) } },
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
