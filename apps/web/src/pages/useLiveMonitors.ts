import { useQuery } from "@tanstack/react-query";
import { listMonitors } from "../api/live";
import { queryKeys } from "../api/queryKeys";

export function useLiveMonitors(enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.liveMonitors,
    queryFn: ({ signal }) => listMonitors(signal),
    refetchInterval: 10000,
    retry: false,
  });
}
