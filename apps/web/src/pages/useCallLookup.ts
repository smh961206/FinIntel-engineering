import type { InfiniteData, UseInfiniteQueryResult } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState } from "react";
import { isProblemError, type ApiSchemas } from "../api/client";

// 403 后即便下一次请求只是断网，也不能恢复旧账单。须等同一查询再次成功。
export function useVisibleRecords<T>(query: {
  data: T | undefined;
  error: unknown;
  isSuccess: boolean;
}) {
  const { error, isSuccess } = query;
  const denied = isProblemError(error) && [401, 403, 404].includes(error.status);
  const [revoked, setRevoked] = useState(false);
  useLayoutEffect(() => {
    if (denied || isSuccess) setRevoked(denied);
  }, [denied, isSuccess]);
  return denied || (revoked && !isSuccess) ? undefined : query.data;
}

// scrollIntoView 会尝试滚动每一层祖先。窄屏时只滚动抽屉正文，保留标题和关闭按钮。
export function focusTaskDetail(node: HTMLElement | null) {
  if (!node) return;
  node.focus({ preventScroll: true });
  const body = node.closest<HTMLElement>('[data-dialog-section="body"]');
  if (body)
    body.scrollTop += node.getBoundingClientRect().top - body.getBoundingClientRect().top - 16;
}

type CallPages = InfiniteData<ApiSchemas["TaskTracePage"]>;
type Outcome =
  "idle" | "searching" | "matched" | "missing" | "ambiguous" | "limit" | "failed" | "stopped";

function requestMatches(records: CallPages | undefined, request: string | null) {
  const matches: { page: number; reservation: string }[] = [];
  if (records && request) {
    records.pages.forEach(({ items }, page) => {
      for (const item of items) {
        if (!("run_id" in item)) continue;
        for (const row of item.supplier_attempts ?? []) {
          if (row.provider_request_id === request) matches.push({ page, reservation: item.id });
        }
      }
    });
  }
  return matches;
}

// 仅沿当前任务的授权游标查询，不从金额、模型或时间推测请求。用户接管后不再自动翻页。
export function useCallLookup(
  reservation: string | null | undefined,
  query: UseInfiniteQueryResult<CallPages>,
  page: number,
  showPage: (index: number) => void,
) {
  const [outcome, setOutcome] = useState<Outcome>("searching");
  const records = useVisibleRecords(query);
  const [request, setRequest] = useState<string | null>(null);
  const matches = requestMatches(records, request);
  const selected = matches.length === 1 ? matches[0] : undefined;
  const seeking = (request || reservation) && outcome === "searching";
  function findRequest(value: string) {
    if (!value && !request) return;
    setRequest(value || null);
    setOutcome(value ? "searching" : "idle");
    if (value && query.isError && records && !query.isFetching) {
      if (query.isFetchNextPageError) void query.fetchNextPage({ cancelRefetch: false });
      else void query.refetch();
    }
  }
  useLayoutEffect(() => {
    if (request && !records) {
      setRequest(null);
      setOutcome("idle");
    }
  }, [records, request]);
  const target = useRef<HTMLParagraphElement>(null);
  const status = useRef<HTMLParagraphElement>(null);
  useLayoutEffect(() => {
    if (!seeking) return;
    const stop = () => setOutcome("stopped");
    const events = ["wheel", "keydown", "pointerdown", "touchstart"];
    for (const event of events) window.addEventListener(event, stop, true);
    return () => {
      for (const event of events) window.removeEventListener(event, stop, true);
    };
  }, [seeking]);

  useLayoutEffect(() => {
    if (!seeking || query.isFetching) return;
    if (query.isError) {
      setOutcome("failed");
      return;
    }
    if (!records) return;
    const { pages, pageParams } = records;
    const next = pages.at(-1)?.next_cursor;
    const more = !!next && query.hasNextPage;
    // 预留编号唯一。供应商请求号可能重复，查完当前任务的可见范围才允许自动跳转。
    if (matches.length > 1) {
      setOutcome("ambiguous");
      return;
    }
    const index = request
      ? more
        ? -1
        : (selected?.page ?? -1)
      : pages.findIndex((p) => p.items.some((item) => "run_id" in item && item.id === reservation));
    if (index !== -1) {
      if (index !== page) showPage(index);
      setOutcome("matched");
      return;
    }
    if (!more) setOutcome("missing");
    else if (pages.length >= 10 || pageParams.includes(next)) setOutcome("limit");
    else void query.fetchNextPage({ cancelRefetch: false });
  }, [
    seeking,
    reservation,
    query,
    page,
    showPage,
    matches.length,
    records,
    request,
    selected?.page,
  ]);

  useLayoutEffect(() => {
    if ((!reservation && !request) || outcome === "stopped" || outcome === "idle") return;
    focusTaskDetail(target.current ?? status.current);
  }, [outcome, reservation, request]);
  const message = {
    idle: "",
    searching: request ? "正在核对本任务的供应商请求号…" : "正在定位账单对应的调用…",
    matched: request && !selected ? "原请求已无法唯一定位，请重新查找。" : "",
    ambiguous: "多个请求使用同一编号，请按尝试和预留分别核对。",
    missing: request
      ? "未找到完整匹配，仅能查找本任务已留存且可见的供应商请求号。"
      : "当前任务没有可见的匹配调用，请核对账单中的任务和预留编号。",
    limit: request
      ? "已停止自动翻页，无法核对全部请求。可手动翻页后再次查找。"
      : "已停止自动翻页，已加载的记录中没有匹配调用，可手动翻页核对。",
    failed: "未能核对该笔调用，请重试读取调用记录。",
    stopped: "已停止自动定位，可继续查看调用记录。",
  };
  return {
    records,
    status,
    findRequest,
    resumeAfterError:
      outcome === "failed" && (request || reservation) ? () => setOutcome("searching") : undefined,
    message: request || reservation ? message[outcome] : "",
    highlight: outcome === "matched" ? (request ? selected?.reservation : reservation) : null,
    matchedRequest: outcome === "matched" && selected ? request : null,
    target,
  };
}
