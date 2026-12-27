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
type Outcome = "searching" | "matched" | "missing" | "limit" | "failed" | "stopped";

// 仅沿当前任务的授权游标查询，不从金额、模型或时间推测请求。用户接管后不再自动翻页。
export function useCallLookup(
  reservation: string | null | undefined,
  query: UseInfiniteQueryResult<CallPages>,
  page: number,
  showPage: (index: number) => void,
) {
  const [outcome, setOutcome] = useState<Outcome>("searching");
  const seeking = reservation && outcome === "searching";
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
    if (!query.data) return;
    const { pages, pageParams } = query.data;
    const index = pages.findIndex((p) =>
      p.items.some((item) => "run_id" in item && item.id === reservation),
    );
    if (index !== -1) {
      if (index !== page) showPage(index);
      setOutcome("matched");
      return;
    }
    const next = pages.at(-1)?.next_cursor;
    if (!next || !query.hasNextPage) setOutcome("missing");
    else if (pages.length >= 10 || pageParams.includes(next)) setOutcome("limit");
    else void query.fetchNextPage({ cancelRefetch: false });
  }, [seeking, reservation, query, page, showPage]);

  useLayoutEffect(() => {
    if (!reservation || outcome === "stopped") return;
    focusTaskDetail(target.current ?? status.current);
  }, [outcome, reservation]);
  const message = {
    searching: "正在定位账单对应的调用…",
    matched: "",
    missing: "当前任务没有可见的匹配调用，请核对账单中的任务和预留编号。",
    limit: "已停止自动翻页，已加载的记录中没有匹配调用，可手动翻页核对。",
    failed: "未能核对该笔调用，请重试读取调用记录。",
    stopped: "已停止自动定位，可继续查看调用记录。",
  };
  return {
    status,
    resumeAfterError:
      outcome === "failed" && reservation ? () => setOutcome("searching") : undefined,
    message: reservation ? message[outcome] : "",
    highlight: outcome === "matched" ? reservation : null,
    target,
  };
}
