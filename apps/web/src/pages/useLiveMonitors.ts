import { useQuery } from "@tanstack/react-query";
import { listMonitors } from "../api/live";

export function useLiveMonitors() {
  return useQuery({
    queryKey: ["live", "monitors"],
    queryFn: ({ signal }) => listMonitors(signal),
    refetchInterval: 10000,
    retry: false,
  });
}
