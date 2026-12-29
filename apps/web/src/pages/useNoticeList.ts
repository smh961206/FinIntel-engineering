import { useInfiniteQuery } from "@tanstack/react-query";
import { listNotifications, type NoticeFilter } from "../api/notifications";
import { queryKeys } from "../api/queryKeys";

export const noticePageSize = 10;

export function useNoticeList(filter: NoticeFilter) {
  return useInfiniteQuery({
    queryKey: [...queryKeys.notifications, "list", filter],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      listNotifications(filter, pageParam, noticePageSize, signal),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    refetchInterval: 30000,
    retry: false,
  });
}
