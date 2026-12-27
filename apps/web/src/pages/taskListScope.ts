import { useEffect, useLayoutEffect, useMemo, useState } from "react";
import type { InfiniteData, UseInfiniteQueryResult } from "@tanstack/react-query";
import type { TaskPage } from "../api/tasks";
import { useSearchParams } from "react-router-dom";

import { taskStateLabels } from "../components/taskStatus";
import { useDebouncedValue } from "../lib/useDebouncedValue";
import { useLayoutStore } from "../stores/layoutStore";
import { useTabState } from "../stores/tabState";
import { readSequenceFilter, readSessionFilter } from "./live/sessionTasks";
import {
  isTaskKindGroup,
  isTaskStateFilter,
  taskKinds,
  taskStateFilterGroup,
} from "./taskPresentation";

function readState(value: unknown) {
  return typeof value === "string" &&
    (Object.hasOwn(taskStateLabels, value) || isTaskStateFilter(value))
    ? value
    : "";
}

function readKind(value: unknown) {
  return typeof value === "string" && (Object.hasOwn(taskKinds, value) || isTaskKindGroup(value))
    ? value
    : "";
}

interface PreviousFilters {
  state: string;
  kind: string;
  unrecovered: boolean;
}

function previousParams(saved: PreviousFilters | null) {
  if (
    !saved ||
    readState(saved.state) !== saved.state ||
    readKind(saved.kind) !== saved.kind ||
    typeof saved.unrecovered !== "boolean"
  )
    return null;
  // 不接受返回地址或额外参数。搜索词、分页和分组只读取普通任务列表自己的标签状态。
  const params = new URLSearchParams();
  if (saved.state) params.set("state", saved.state);
  if (saved.kind) params.set("kind", saved.kind);
  if (saved.unrecovered && taskStateFilterGroup(saved.state) === "failed")
    params.set("unrecovered", "1");
  return params;
}

export function useTaskListScope() {
  const [params, setParams] = useSearchParams();
  const liveSessionId = readSessionFilter(params.get("live_session_id"));
  const sequence = liveSessionId ? readSequenceFilter(params.get("sequence")) : null;
  const invalidScope =
    (params.has("live_session_id") &&
      (!liveSessionId || params.getAll("live_session_id").length !== 1)) ||
    (params.has("sequence") && (sequence === null || params.getAll("sequence").length !== 1));
  const scoped = invalidScope || !!liveSessionId;
  const scope = invalidScope
    ? "invalid"
    : liveSessionId
      ? liveSessionId + "/" + String(sequence)
      : "";
  const storedState = useLayoutStore((store) => store.taskStateFilter);
  const setStoredState = useLayoutStore((store) => store.setTaskStateFilter);
  const [storedKind, setStoredKind] = useTabState("tasks.kind", "");
  const [regularSearch, setRegularSearch] = useTabState("tasks.search", "");
  const [regularGrouped, setRegularGrouped] = useTabState("tasks.grouped", true);
  const [grouped, setGrouped] = useTabState("tasks.live.grouped", regularGrouped);
  const [liveSearch, setLiveSearch] = useTabState<{ scope: string; value: string } | null>(
    "tasks.live.search",
    null,
  );
  const [previous, setPrevious] = useTabState<PreviousFilters | null>("tasks.previous", null);
  const [page] = useTabState("tasks.page", { scope: "", page: 0 });
  const [collapsed, setCollapsed] = useTabState<string[]>(
    scoped ? "tasks.live.collapsed" : "tasks.collapsed",
    [],
  );
  const state = readState(params.get("state")) || (scoped ? "" : readState(storedState));
  const kind = readKind(params.get("kind") ?? (scoped ? "" : storedKind));
  const stateGroup = taskStateFilterGroup(state);
  const unrecovered = stateGroup === "failed" && params.get("unrecovered") === "1";
  const search = scoped
    ? liveSearch?.scope === scope && typeof liveSearch.value === "string"
      ? liveSearch.value
      : ""
    : regularSearch;
  const query = search.trim();
  const input = useMemo(() => ({ scope, query }), [scope, query]);
  const debounced = useDebouncedValue(input, 220);
  // 只延迟当前范围里的输入，不允许上一场的关键词短暂出现在另一场的请求里。
  const serverQuery = query && debounced.scope === scope ? debounced.query : query;

  const hasPrevious = Boolean(
    state || kind || query || page.page || !regularGrouped || collapsed.length,
  );
  useEffect(() => {
    if (scoped) return;
    if (!hasPrevious) {
      if (previous) setPrevious(null);
    } else if (
      previous?.state !== state ||
      previous.kind !== kind ||
      previous.unrecovered !== unrecovered
    ) {
      setPrevious({ state, kind, unrecovered });
    }
  }, [hasPrevious, kind, previous, scoped, setPrevious, state, unrecovered]);

  const [offset, setOffset] = useTabState("tasks.previousOffset", 0);
  const [restoring, setRestoring] = useState<RestoreGoal | null>(null);
  useLayoutEffect(() => {
    if (scoped) return;
    const workspace = document.getElementById("app-workspace");
    if (!workspace) return;
    return () => setOffset(workspace.scrollTop);
  }, [scoped, setOffset]);

  const patchParams = (update: (next: URLSearchParams) => void) => {
    const next = new URLSearchParams(params);
    update(next);
    setParams(next, { replace: true });
  };

  const setSearch = (value: string) => {
    if (scoped) setLiveSearch({ scope, value });
    else setRegularSearch(value);
  };

  const setStateFilter = (value: string) => {
    if (!scoped) setStoredState(value);
    patchParams((next) => {
      if (value) next.set("state", value);
      else next.delete("state");
      if (value !== "failed" && value !== "FAILED") next.delete("unrecovered");
    });
  };
  const setKind = (value: string) => {
    if (!scoped) setStoredKind(value);
    patchParams((next) => {
      if (value) next.set("kind", value);
      else next.delete("kind");
    });
  };

  const clearFilters = (mode: "ordinary" | "whole-session" | "remove-session") => {
    if (!scoped || mode === "remove-session") {
      setStoredKind("");
      setStoredState("");
      setRegularSearch(mode === "remove-session" ? search : "");
    }
    if (scoped) setLiveSearch(null);
    patchParams((next) => {
      if (mode === "remove-session") next.delete("live_session_id");
      if (mode !== "ordinary") next.delete("sequence");
      for (const key of ["unrecovered", "kind", "state"]) next.delete(key);
    });
  };
  const removeSequence = () => {
    setLiveSearch({ scope: liveSessionId + "/null", value: search });
    patchParams((next) => next.delete("sequence"));
  };

  const target = scoped ? previousParams(previous) : null;
  const restore = target
    ? () => {
        const pageScope = JSON.stringify([
          target.get("state") ?? "",
          target.get("kind") ?? "",
          regularSearch,
          "",
          target.has("unrecovered"),
          null,
        ]);
        const pageNumber =
          page.scope === pageScope && Number.isSafeInteger(page.page) && page.page >= 0
            ? page.page
            : 0;
        setRestoring({ scope: pageScope, page: pageNumber, offset });
        setParams(target, { replace: true });
      }
    : undefined;

  return {
    state,
    stateGroup,
    kind,
    search,
    query,
    serverQuery,
    liveSessionId,
    unrecovered,
    sequence,
    invalidScope,
    collapsed,
    setCollapsed,
    setKind,
    setSearch,
    setStateFilter,
    clearFilters,
    grouped: scoped ? grouped : regularGrouped,
    setGrouped: scoped ? setGrouped : setRegularGrouped,
    pageKey: invalidScope ? "tasks.invalid.page" : scoped ? "tasks.live.page" : "tasks.page",
    removeSequence,
    removeUnrecovered: () => patchParams((next) => next.delete("unrecovered")),
    restore,
    restoring: scoped ? null : restoring,
  };
}

interface RestoreGoal {
  scope: string;
  page: number;
  offset: number;
}

// 只有用户显式恢复后才续读冷缓存。使用新查询的游标，不保存或重放上次的游标。
export function useTaskPageRestore(
  goal: RestoreGoal | null,
  scope: string,
  page: number,
  query: UseInfiniteQueryResult<InfiniteData<TaskPage>>,
) {
  const [, setPage] = useTabState("tasks.page", { scope, page });
  const [finished, setFinished] = useState<RestoreGoal | null>(null);
  const [hint, setHint] = useState("");
  const active = goal && goal !== finished && goal.scope === scope;
  useLayoutEffect(() => {
    if (!active) return;
    const stop = () => {
      // 在途续页可以落入缓存，但不能把开始阅读的用户带去下一页。
      if (goal.page !== page) setPage({ scope, page });
      setFinished(goal);
      setHint("");
    };
    const events = ["wheel", "keydown", "pointerdown", "touchstart"];
    for (const event of events) window.addEventListener(event, stop, true);
    return () => {
      for (const event of events) window.removeEventListener(event, stop, true);
    };
  }, [active, goal, scope, page, setPage]);

  useLayoutEffect(() => {
    if (!goal || !active) {
      setHint("");
      return;
    }
    if (query.isError) {
      setFinished(goal);
      return;
    }
    if (!query.data) return;
    if (page === goal.page) {
      const workspace = document.getElementById("app-workspace");
      if (workspace && Number.isFinite(goal.offset) && goal.offset >= 0)
        workspace.scrollTop = goal.offset;
      setFinished(goal);
      return;
    }
    if (query.isFetching) return;
    const next = query.data.pages.at(-1)?.next_cursor;
    if (
      query.hasNextPage &&
      next &&
      !query.data.pageParams.includes(next) &&
      query.data.pages.length < 10
    ) {
      setHint("正在恢复之前的页码…");
      void query.fetchNextPage({ cancelRefetch: false });
    } else {
      setHint("已恢复筛选，原页暂时无法定位，当前显示已加载的最后一页。");
    }
  }, [active, goal, page, query]);
  return active ? hint : "";
}
