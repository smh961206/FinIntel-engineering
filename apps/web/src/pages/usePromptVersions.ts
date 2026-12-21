import { useInfiniteQuery } from "@tanstack/react-query";
import { listPromptVersions } from "../api/prompts";

export const versionLabels = {
  draft: "草稿",
  published: "已发布",
  retired: "历史版本",
  discarded: "已丢弃",
};
export const historyKey = (id: string) => ["prompts", id, "versions"] as const;

export function usePromptVersions(id: string, discarded = false) {
  return useInfiniteQuery({
    queryKey: [...historyKey(id), discarded],
    queryFn: ({ pageParam, signal }) => listPromptVersions(id, pageParam, signal, discarded),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}
