import { useQuery } from "@tanstack/react-query";
import { listMonitors } from "../api/live";
import { queryKeys } from "../api/queryKeys";

export function useLiveMonitors() {
  return useQuery({
    queryKey: queryKeys.liveMonitors,
    queryFn: ({ signal }) => listMonitors(signal),
    refetchInterval: 10000,
    retry: false,
  });
}
