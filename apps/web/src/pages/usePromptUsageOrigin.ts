import { useQuery } from "@tanstack/react-query";
import { listPrompts, readPromptVersion } from "../api/prompts";
import { inPromptCatalog } from "./promptCatalog";
import type { UsageScope } from "./promptUsage";

export function useUsageOrigin(source: UsageScope | null | undefined) {
  const id = source?.version ?? "";
  const catalog = useQuery({
    queryKey: ["prompts"],
    queryFn: ({ signal }) => listPrompts(signal),
    enabled: !!source,
    retry: false,
  });
  const selected = useQuery({
    queryKey: ["prompt-version", id],
    queryFn: ({ signal }) => readPromptVersion(id, signal),
    enabled: !!source,
    retry: false,
  });
  const template = catalog.data?.find(
    (item) => item.id === source?.template && inPromptCatalog(item),
  );
  const version = selected.data;
  const valid =
    !!source &&
    catalog.isSuccess &&
    selected.isSuccess &&
    template &&
    version?.id === id &&
    version.template_id === template.id &&
    version.state !== "discarded";
  return {
    title: valid ? template.name + " · V" + String(version.revision) : null,
    pending: catalog.isPending || selected.isPending,
    fetching: catalog.isFetching || selected.isFetching,
    retry: () => {
      void catalog.refetch();
      void selected.refetch();
    },
  };
}
