import { useQuery } from "@tanstack/react-query";
import { listPromptTests, readPromptVersion } from "../api/prompts";
import type { Task } from "../api/tasks";
import { isPromptReviewKind } from "./taskPresentation";

export const promptTestsKey = (id: string) => ["prompt-tests", id] as const;
const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;

export function reviewTaskHref(
  taskId: string,
  templateId: string,
  versionId: string,
  inDirectory: boolean,
) {
  const path = "/tasks/" + encodeURIComponent(taskId);
  if (![taskId, templateId, versionId].every((id) => uuid.test(id))) return path;
  return (
    path +
    "?" +
    new URLSearchParams({
      from: inDirectory ? "review-directory" : "review-template",
      reviewTemplate: templateId,
      reviewVersion: versionId,
      reviewTask: taskId,
    }).toString()
  );
}

export function reviewAnchor(params: URLSearchParams) {
  const template = params.get("reviewTemplate");
  const version = params.get("reviewVersion");
  const task = params.get("reviewTask");
  if (!template || !version || !task || ![template, version, task].every((id) => uuid.test(id)))
    return null;
  return { template, version, task };
}

// 只认评测行携带的来源，并用同一模板的授权数据核对。任务的结果地址本身不构成来源。
export function useReviewReturn(params: URLSearchParams, task: Task | undefined) {
  const origin = params.get("from");
  const anchor = reviewAnchor(params);
  const source =
    task &&
    isPromptReviewKind(task.kind) &&
    anchor?.task === task.id &&
    (origin === "review-directory" || origin === "review-template") &&
    params.size === 4 &&
    (!task.result_resource_url || task.result_resource_url === "/prompts/" + anchor.template)
      ? anchor
      : null;
  const template = source?.template ?? "";
  const version = source?.version ?? "";
  const tests = useQuery({
    queryKey: promptTestsKey(template),
    queryFn: ({ signal }) => listPromptTests(template, signal),
    enabled: !!source,
    retry: false,
  });
  const selected = useQuery({
    queryKey: ["prompt-version", version],
    queryFn: ({ signal }) => readPromptVersion(version, signal),
    enabled: !!source,
    retry: false,
  });
  if (!source || tests.isPending || selected.isPending) return null;
  if (
    !tests.isSuccess ||
    !selected.isSuccess ||
    selected.data.state === "discarded" ||
    selected.data.id !== version ||
    selected.data.template_id !== template ||
    !tests.data.items.some((row) => row.id === source.task)
  )
    return { unavailable: true } as const;
  const path = origin === "review-directory" ? "/prompts" : "/prompts/" + template;
  return {
    unavailable: false,
    path:
      path +
      "?" +
      new URLSearchParams({
        view: "history",
        reviewTemplate: template,
        reviewVersion: version,
        reviewTask: source.task,
      }).toString(),
  } as const;
}
