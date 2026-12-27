import { api, type ApiSchemas, writeHeaders } from "./client";

export type Glossary = ApiSchemas["Glossary"];
export type GlossaryTerm = ApiSchemas["GlossaryTerm"];
export type GlossaryVersion = ApiSchemas["GlossaryVersionInfo"];

function required<T>(data: T | undefined): T {
  if (!data) throw new Error("词库服务未返回数据");
  return data;
}

function scope(creatorId: string | null) {
  return { query: creatorId ? { creator_id: creatorId } : {} };
}

export async function readGlossary(creatorId: string | null, signal: AbortSignal) {
  return required((await api.GET("/glossary", { params: scope(creatorId), signal })).data);
}

export async function listGlossaryVersions(creatorId: string | null, signal: AbortSignal) {
  return required((await api.GET("/glossary/versions", { params: scope(creatorId), signal })).data);
}

export async function readGlossaryVersion(id: string, signal?: AbortSignal) {
  return required(
    (await api.GET("/glossary/versions/{id}", { signal: signal ?? null, params: { path: { id } } }))
      .data,
  );
}

export async function saveGlossary(body: ApiSchemas["GlossaryWrite"], csrf: string, key: string) {
  return required(
    (
      await api.POST("/glossary/versions", {
        params: { header: writeHeaders(csrf, key) },
        body,
      })
    ).data,
  );
}

export function glossaryEtag(version: GlossaryVersion) {
  return `"glossary-${version.id}-${version.revision}-${version.state}"`;
}

export async function publishGlossary(version: GlossaryVersion, csrf: string, key: string) {
  if (!version.id) throw new Error("请先保存草稿");
  return required(
    (
      await api.POST("/glossary/versions/{id}/publish", {
        params: {
          path: { id: version.id },
          header: {
            ...writeHeaders(csrf, key),
            "If-Match": glossaryEtag(version),
          },
        },
      })
    ).data,
  );
}

export async function discardGlossaryDraft(version: GlossaryVersion, csrf: string, key: string) {
  if (!version.id) throw new Error("请先保存草稿");
  return required(
    (
      await api.POST("/glossary/versions/{id}/discard", {
        params: {
          path: { id: version.id },
          header: {
            ...writeHeaders(csrf, key),
            "If-Match": glossaryEtag(version),
          },
        },
      })
    ).data,
  );
}

export async function rollbackGlossary(
  version: GlossaryVersion,
  body: ApiSchemas["GlossaryRollbackWrite"],
  csrf: string,
  key: string,
) {
  if (!version.id) throw new Error("历史词库版本不存在");
  return required(
    (
      await api.POST("/glossary/versions/{id}/rollback", {
        params: {
          path: { id: version.id },
          header: { ...writeHeaders(csrf, key), "If-Match": glossaryEtag(version) },
        },
        body,
      })
    ).data,
  );
}
