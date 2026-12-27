import { useEffect, useLayoutEffect, useMemo, useState } from "react";
import type { InfiniteData, UseInfiniteQueryResult } from "@tanstack/react-query";
import type { TaskPage } from "../api/tasks";
import { useSearchParams } from "react-router-dom";

import {
  readTaskFilters,
  readTaskSort,
  type TaskSort,
  removeInvalidTaskFilters,
  writeTaskFilters,
  taskPageScope,
  useTaskToday,
  type TaskFilters,
  type TaskFocus,
} from "./taskFilters";
import type { TaskView } from "./taskViews";
import { taskStateLabels } from "../components/taskStatus";
import { useDebouncedValue } from "../lib/useDebouncedValue";
import { isOverviewTaskScope } from "../stores/closedTabPath";
import { useLayoutStore } from "../stores/layoutStore";
import { useTabState } from "../stores/tabState";
import { readSequenceFilter, readSessionFilter } from "./live/sessionTasks";
import {
  isTaskKindGroup,
  isTaskStateFilter,
  retiredState,
  taskKinds,
  taskStateFilterGroup,
} from "./taskPresentation";

function readState(value: unknown) {
  if (retiredState(value)) return "";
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
  extra?: string;
}

function previousParams(saved: PreviousFilters | null) {
  if (
    !saved ||
    (!retiredState(saved.state) && readState(saved.state) !== saved.state) ||
    readKind(saved.kind) !== saved.kind ||
    typeof saved.unrecovered !== "boolean"
  )
    return null;
  // 不接受返回地址或额外参数。搜索词、分页和分组只读取普通任务列表自己的标签状态。
  const params = new URLSearchParams();
  if (readState(saved.state)) params.set("state", saved.state);
  if (saved.kind) params.set("kind", saved.kind);
  if (saved.unrecovered && taskStateFilterGroup(saved.state) === "failed")
    params.set("unrecovered", "1");
  if (saved.extra !== undefined) {
    if (typeof saved.extra !== "string" || saved.extra.length > 512) return null;
    const copied = new URLSearchParams(saved.extra);
    const filters = readTaskFilters(copied);
    if (
      !filters ||
      Object.keys(filters).length !== copied.size ||
      copied.toString() !== saved.extra
    )
      return null;
    writeTaskFilters(params, filters);
  }
  return params;
}

export function useTaskListScope() {
  const [incoming, setParams] = useSearchParams();
  const retired = incoming.getAll("state").length === 1 && retiredState(incoming.get("state"));
  const oldFocus = incoming.getAll("focus").length === 1 && incoming.get("focus") === "partial";
  const params = new URLSearchParams(incoming);
  if (retired) params.delete("state");
  if (oldFocus) params.delete("focus");
  const today = useTaskToday();
  const parsed = readTaskFilters(params);
  const invalidFilters = parsed === null || params.has("created_before");
  const filters = parsed ?? {};
  const hasAdvanced = Object.keys(filters).length > 0;
  const extra = new URLSearchParams(filters).toString();
  const overview = isOverviewTaskScope(params);
  const invalidOverview = params.has("from") && !overview;
  const liveSessionId = readSessionFilter(params.get("live_session_id"));
  const sequence = liveSessionId ? readSequenceFilter(params.get("sequence")) : null;
  const invalidScope =
    invalidOverview ||
    invalidFilters ||
    (params.has("live_session_id") &&
      (!liveSessionId || params.getAll("live_session_id").length !== 1)) ||
    (params.has("sequence") && (sequence === null || params.getAll("sequence").length !== 1));
  const scoped = invalidScope || overview || !!liveSessionId;
  const scopeKey = overview ? "tasks.overview" : "tasks.live";
  const liveScope = liveSessionId ? liveSessionId + "/" + String(sequence) : "";
  const scope = invalidScope ? "invalid" : overview ? "overview" : liveScope;
  const storedState = useLayoutStore((store) => store.taskStateFilter);
  const setStoredState = useLayoutStore((store) => store.setTaskStateFilter);
  const [storedKind, setStoredKind] = useTabState("tasks.kind", "");
  const [regularSearch, setRegularSearch] = useTabState("tasks.search", "");
  const [regularGrouped, setRegularGrouped] = useTabState<TaskView["grouped"]>(
    "tasks.grouped",
    "content",
  );
  const [grouped, setGrouped] = useTabState(scopeKey + ".grouped", regularGrouped);
  const [regularSort, setRegularSort] = useTabState<TaskSort>("tasks.sort", "created");
  const [originSort, setOriginSort] = useTabState<TaskSort>(scopeKey + ".sort", "created");
  const [scopedSearch, setScopedSearch] = useTabState<{ scope: string; value: string } | null>(
    scopeKey + ".search",
    null,
  );
  const [previous, setPrevious] = useTabState<PreviousFilters | null>("tasks.previous", null);
  const [page] = useTabState("tasks.page", { scope: "", page: 0 });
  const [collapsed, setCollapsed] = useTabState<string[]>(
    scoped ? scopeKey + ".collapsed" : "tasks.collapsed",
    [],
  );
  useEffect(() => {
    if (!scoped && (retired || retiredState(storedState))) setStoredState("");
    if (retired || oldFocus) {
      const next = new URLSearchParams(incoming);
      if (retired) next.delete("state");
      if (oldFocus) next.delete("focus");
      setParams(next, { replace: true });
    }
  }, [incoming, oldFocus, retired, scoped, setParams, setStoredState, storedState]);
  const state = readState(params.get("state")) || (scoped || retired ? "" : readState(storedState));
  const kind = readKind(params.get("kind") ?? (scoped ? "" : storedKind));
  const stateGroup = taskStateFilterGroup(state);
  const unrecovered = stateGroup === "failed" && params.get("unrecovered") === "1";
  // 总览的「查看全部」每次从无搜索的链接进入，标签自身刷新则可恢复关键词。
  const search = scoped
    ? (!overview || params.has("search")) &&
      scopedSearch?.scope === scope &&
      typeof scopedSearch.value === "string"
      ? scopedSearch.value
      : ""
    : regularSearch;
  const query = search.trim();
  const input = useMemo(() => ({ scope, query }), [scope, query]);
  const debounced = useDebouncedValue(input, 220);
  // 只延迟当前范围里的输入，不允许上一场的关键词短暂出现在另一场的请求里。
  const serverQuery = query && debounced.scope === scope ? debounced.query : query;

  const hasPrevious = Boolean(
    state || kind || query || extra || page.page || !regularGrouped || collapsed.length,
  );
  useEffect(() => {
    if (scoped) return;
    if (!hasPrevious) {
      if (previous) setPrevious(null);
    } else if (
      previous?.state !== state ||
      previous.kind !== kind ||
      previous.unrecovered !== unrecovered ||
      (previous.extra ?? "") !== extra
    ) {
      setPrevious({ state, kind, unrecovered, ...(extra ? { extra } : {}) });
    }
  }, [extra, hasPrevious, kind, previous, scoped, setPrevious, state, unrecovered]);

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
    if (scoped) setScopedSearch({ scope, value });
    else setRegularSearch(value);
    if (overview && !!value !== params.has("search")) {
      patchParams((next) => {
        if (value) next.set("search", "1");
        else next.delete("search");
      });
    }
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

  const changeSequence = (next: URLSearchParams, target: number | null) => {
    if (!liveSessionId || target === sequence) return;
    setScopedSearch({ scope: liveSessionId + "/" + String(target), value: search });
    if (target === null) next.delete("sequence");
    else next.set("sequence", String(target));
  };

  const setFocus = (value: TaskFocus | undefined) =>
    patchParams((next) => {
      if (!value || filters.focus === value) next.delete("focus");
      else next.set("focus", value);
    });
  const removeFilters = (keys: readonly (keyof TaskFilters)[]) =>
    patchParams((next) => {
      for (const key of keys) next.delete(key);
    });
  const applyView = (view: TaskView, target: number | null = sequence, draft?: TaskFilters) => {
    if (invalidScope || (overview && view.state && view.state !== "active")) return;
    if (target !== null && (!liveSessionId || readSequenceFilter(String(target)) !== target))
      return;
    const state = overview ? "active" : view.state === "unrecovered" ? "failed" : view.state;
    if (scoped) setGrouped(view.grouped);
    else {
      setStoredState(state);
      setStoredKind(view.kind);
      setRegularGrouped(view.grouped);
    }
    // 一次导航更新全部条件，保留场次、分片、总览与当前范围的关键词。
    patchParams((next) => {
      changeSequence(next, target);
      if (draft) writeTaskFilters(next, draft);
      else if (view.period) {
        next.delete("created_from");
        next.delete("created_to");
        next.set("period", view.period);
      }
      if (state) next.set("state", state);
      else next.delete("state");
      if (view.kind) next.set("kind", view.kind);
      else next.delete("kind");
      if (view.state === "unrecovered") next.set("unrecovered", "1");
      else next.delete("unrecovered");
    });
  };

  const clearFilters = (mode: "ordinary" | "whole-session" | "remove-scope") => {
    if (mode === "remove-scope") {
      if (invalidFilters) return patchParams(removeInvalidTaskFilters);
      // 显式移除只带走允许保留的普通条件，不把未知来源参数带回任务中心。
      const keepKind = overview ? kind : "";
      setStoredKind(keepKind);
      setStoredState("");
      setRegularSearch(search);
      setScopedSearch(null);
      const ordinary = new URLSearchParams(keepKind ? { kind: keepKind } : {});
      writeTaskFilters(ordinary, filters);
      setParams(ordinary, { replace: true });
      return;
    }
    if (scoped) setScopedSearch(null);
    else {
      setStoredKind("");
      setStoredState("");
      setRegularSearch("");
    }
    patchParams((next) => {
      writeTaskFilters(next, {});
      if (mode === "whole-session") next.delete("sequence");
      if (!overview) next.delete("state");
      next.delete("kind");
      next.delete("unrecovered");
      next.delete("search");
    });
  };
  const removeSequence = () => patchParams((next) => changeSequence(next, null));

  const target = scoped ? previousParams(previous) : null;
  const restore = target
    ? () => {
        const pageScope = taskPageScope(
          [
            target.get("state") ?? "",
            target.get("kind") ?? "",
            regularSearch,
            "",
            target.has("unrecovered"),
            null,
          ],
          readTaskFilters(target) ?? {},
          today,
          regularGrouped ? "created" : readTaskSort(regularSort),
        );
        const pageNumber =
          page.scope === pageScope && Number.isSafeInteger(page.page) && page.page >= 0
            ? page.page
            : 0;
        setRestoring({ scope: pageScope, page: pageNumber, offset });
        setParams(target, { replace: true });
      }
    : undefined;

  return {
    scope,
    filters,
    today,
    focus: filters.focus,
    setFocus,
    removeFilters,
    hasAdvanced,
    invalidFilters,
    state,
    stateGroup,
    kind,
    search,
    query,
    serverQuery,
    liveSessionId,
    overview,
    invalidOverview,
    unrecovered,
    sequence,
    invalidScope,
    collapsed,
    setCollapsed,
    setKind,
    setSearch,
    setStateFilter,
    applyView,
    clearFilters,
    sort: (scoped ? grouped : regularGrouped)
      ? "created"
      : readTaskSort(scoped ? originSort : regularSort),
    setSort: scoped ? setOriginSort : setRegularSort,
    grouped: scoped ? grouped : regularGrouped,
    setGrouped: scoped ? setGrouped : setRegularGrouped,
    pageKey: invalidScope ? "tasks.invalid.page" : scoped ? scopeKey + ".page" : "tasks.page",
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
