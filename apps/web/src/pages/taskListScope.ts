import { useEffect, useLayoutEffect, useMemo, useState, type MouseEvent } from "react";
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
import { readUsageScope, usageKeys, type PromptUsage } from "./promptUsage";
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
  if (retiredState(value)) return "PARTIAL_SUCCESS";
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
  if (saved.state) params.set("state", readState(saved.state));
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

// 同一场次的不同处理阶段会生成相同的计数名，不能共享旧阶段的搜索或输入法草稿。
function liveSearchKey(params: URLSearchParams) {
  const metric = params.get("metric");
  const part = readSequenceFilter(params.get("sequence"));
  const legacy =
    readSessionFilter(params.get("live_session_id")) +
    "/" +
    String(part) +
    (metric ? "/" + metric : "");
  const scope = JSON.stringify([
    ...(params.has("prompt_usage") ? usageKeys.map((key) => params.get(key)) : []),
    ...(params.has("picked") ? ["picked"] : []),
    legacy,
    readKind(params.get("kind")),
    readState(params.get("state")),
    params.get("unrecovered") === "1",
  ]);
  return { scope, legacy };
}

export function useTaskListScope() {
  const [incoming, setParams] = useSearchParams();
  const params = new URLSearchParams(incoming);
  // 旧状态只作为精确条件保留。与同义的摘要条件合并，其他条件仍取交集。
  if (params.getAll("state").length === 1 && retiredState(params.get("state"))) {
    params.set("state", "PARTIAL_SUCCESS");
    if (params.getAll("focus").length === 1 && params.get("focus") === "partial")
      params.delete("focus");
  }
  const today = useTaskToday();
  const parsed = readTaskFilters(params);
  const usage = readUsageScope(params);
  const liveSessionId = readSessionFilter(params.get("live_session_id"));
  // 普通列表兼容旧类型，直播来源不能因类型或状态损坏而静默扩大范围。
  const invalidKind =
    (!!liveSessionId || !!usage) &&
    params.has("kind") &&
    (params.getAll("kind").length !== 1 || !readKind(params.get("kind")));
  const invalidState =
    params.getAll("state").length > 1 ||
    ((!!liveSessionId || !!usage) && params.has("state") && !readState(params.get("state")));
  const invalidUnrecovered =
    (!!liveSessionId || !!usage) &&
    params.has("unrecovered") &&
    (invalidState ||
      params.getAll("unrecovered").length !== 1 ||
      params.get("unrecovered") !== "1" ||
      taskStateFilterGroup(readState(params.get("state"))) !== "failed");
  const invalidFilters =
    parsed === null ||
    params.has("created_before") ||
    invalidKind ||
    invalidState ||
    invalidUnrecovered;
  const filters = parsed ?? {};
  const hasAdvanced = Object.keys(filters).length > 0;
  const extra = new URLSearchParams(filters).toString();
  const overview = isOverviewTaskScope(params);
  const invalidOverview = usage === null || (params.has("from") && !overview && !usage);
  const sequence = liveSessionId ? readSequenceFilter(params.get("sequence")) : null;
  const picked = params.has("picked");
  const invalidScope =
    invalidOverview ||
    (picked &&
      (!liveSessionId ||
        params.getAll("picked").length !== 1 ||
        params.get("picked") !== "1" ||
        !!filters.metric)) ||
    invalidFilters ||
    (!!filters.metric && !liveSessionId) ||
    (params.has("live_session_id") &&
      (!liveSessionId || params.getAll("live_session_id").length !== 1)) ||
    (params.has("sequence") && (sequence === null || params.getAll("sequence").length !== 1));
  const scoped = invalidScope || overview || !!usage || !!liveSessionId;
  const scopeKey = usage ? "tasks.prompt" : overview ? "tasks.overview" : "tasks.live";
  const live = liveSessionId || usage ? liveSearchKey(params) : null;
  const scope = invalidScope ? "invalid" : overview ? "overview" : (live?.scope ?? "");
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
  const [, setLiveSearch] = useTabState<{ scope: string; value: string } | null>(
    "tasks.live.search",
    null,
  );
  const [, setLiveGrouped] = useTabState("tasks.live.grouped", regularGrouped);
  const [, setLiveSort] = useTabState<TaskSort>("tasks.live.sort", "created");
  const [previous, setPrevious] = useTabState<PreviousFilters | null>("tasks.previous", null);
  const [page] = useTabState("tasks.page", { scope: "", page: 0 });
  const [collapsed, setCollapsed] = useTabState<string[]>(
    scoped ? scopeKey + ".collapsed" : "tasks.collapsed",
    [],
  );
  const state = readState(params.get("state")) || (scoped ? "" : readState(storedState));
  const kind = readKind(params.get("kind") ?? (scoped ? "" : storedKind));
  const stateGroup = taskStateFilterGroup(state);
  const unrecovered = stateGroup === "failed" && params.get("unrecovered") === "1";
  const sort = (scoped ? grouped : regularGrouped)
    ? "created"
    : readTaskSort(scoped ? originSort : regularSort);
  const [livePage] = useTabState<{ scope: string } | null>("tasks.live.page", null);
  // 旧标签的搜索记录缺少阶段，只有完整分页范围也相符才沿用。
  const sameLegacyPage =
    !invalidScope &&
    !usage &&
    live &&
    scopedSearch?.scope === live.legacy &&
    typeof scopedSearch.value === "string" &&
    livePage?.scope ===
      taskPageScope(
        [state, kind, scopedSearch.value, liveSessionId, unrecovered, sequence],
        filters,
        today,
        sort,
      );
  // 总览的「查看全部」每次从无搜索的链接进入，标签自身刷新则可恢复关键词。
  const search = scoped
    ? (!overview || params.has("search")) &&
      (scopedSearch?.scope === scope || sameLegacyPage) &&
      typeof scopedSearch.value === "string"
      ? scopedSearch.value
      : ""
    : regularSearch;
  useEffect(() => {
    if (sameLegacyPage) setScopedSearch({ scope, value: search });
  }, [sameLegacyPage, scope, search, setScopedSearch]);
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

  const patchParams = (update: (next: URLSearchParams) => void, keepSearch = true) => {
    const next = new URLSearchParams(params);
    update(next);
    // 只有列表内主动调整才把已确认的关键词交给新范围。
    if (live && !invalidScope && keepSearch) {
      const target = liveSearchKey(next).scope;
      if (scope !== target) setScopedSearch({ scope: target, value: search });
    }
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

  // 手动选场只改变场次，保留用户已经确认的任务条件。直播来源必须先显式移除。
  const pickSession = (id: string) => {
    if (
      invalidScope ||
      overview ||
      (liveSessionId && !picked) ||
      (id && !readSessionFilter(id)) ||
      id === liveSessionId
    )
      return;
    const next = new URLSearchParams(params);
    next.delete("sequence");
    if (id) {
      next.set("live_session_id", id);
      next.set("picked", "1");
      if (state) next.set("state", state);
      if (kind) next.set("kind", kind);
      if (!picked && !usage) {
        setGrouped(regularGrouped);
        setOriginSort(regularSort);
      }
      setScopedSearch({ scope: liveSearchKey(next).scope, value: search });
    } else {
      next.delete("live_session_id");
      next.delete("picked");
      if (usage) {
        setScopedSearch({ scope: liveSearchKey(next).scope, value: search });
        setParams(next, { replace: true });
        return;
      }
      setStoredState(state);
      setStoredKind(kind);
      setRegularGrouped(grouped);
      setRegularSort(originSort);
      setRegularSearch(search);
      setScopedSearch(null);
    }
    setParams(next, { replace: true });
  };

  function removeUsage() {
    const next = new URLSearchParams(params);
    for (const key of usageKeys) next.delete(key);
    if (picked) {
      setLiveSearch({ scope: liveSearchKey(next).scope, value: search });
      setLiveGrouped(grouped);
      setLiveSort(originSort);
    } else {
      setStoredState(state);
      setStoredKind(kind);
      setRegularGrouped(grouped);
      setRegularSort(originSort);
      setRegularSearch(search);
    }
    setScopedSearch(null);
    setParams(next, { replace: true });
  }
  const clearFilters = (mode: "ordinary" | "whole-session" | "remove-scope") => {
    if (mode === "remove-scope") {
      if (invalidFilters)
        return patchParams((next) => {
          removeInvalidTaskFilters(next);
          if (invalidKind) next.delete("kind");
          if (invalidState) next.delete("state");
          if (invalidUnrecovered) next.delete("unrecovered");
        });
      // 显式移除只带走允许保留的普通条件，不把未知来源参数带回任务中心。
      const keepKind = overview ? kind : "";
      setStoredKind(keepKind);
      setStoredState("");
      setRegularSearch(search);
      setScopedSearch(null);
      const ordinary = new URLSearchParams(keepKind ? { kind: keepKind } : {});
      writeTaskFilters(ordinary, filters);
      ordinary.delete("metric");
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
    }, false);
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
    focus: filters.focus === "partial" ? undefined : filters.focus,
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
    picked,
    pickSession,
    usage,
    removeUsage,
    changeUsage: (value: PromptUsage) => patchParams((next) => next.set("prompt_usage", value)),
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
    sort,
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

interface TaskPosition {
  id: string;
  top: number;
}

interface RestoreGoal {
  scope: string;
  page: number;
  offset?: number;
  row?: TaskPosition;
}

function focusTaskRow(workspace: HTMLElement, position: TaskPosition) {
  const row = Array.from(workspace.querySelectorAll<HTMLAnchorElement>("a[data-task-id]")).find(
    (link) => link.dataset.taskId === position.id,
  );
  if (!row) return;
  row.focus({ preventScroll: true });
  if (Number.isFinite(position.top))
    workspace.scrollTop +=
      row.getBoundingClientRect().top - workspace.getBoundingClientRect().top - position.top;
  // 屏幕大小变化时避开吸顶筛选栏和底部分页。
  row.scrollIntoView({ block: "nearest" });
}

// 主动恢复普通筛选或重新进入原标签时，只沿新查询的游标续读。标签滚动由应用外壳恢复。
export function useTaskPageRestore(
  requested: RestoreGoal | null,
  pageKey: string,
  scope: string,
  page: number,
  query: UseInfiniteQueryResult<InfiniteData<TaskPage>>,
) {
  const [saved, setPage] = useTabState(pageKey, { scope, page });
  const [position, setPosition] = useTabState<
    (TaskPosition & { scope: string; page: number; key: string }) | null
  >("tasks.returnRow", null);
  // 只消费进入列表时的记录。新点击留给下次返回，筛选和翻页不重新定位。
  const [entry] = useState(position);
  useLayoutEffect(() => {
    if (entry) setPosition(null);
  }, [entry, setPosition]);
  function rememberRow(event: MouseEvent<HTMLDivElement>) {
    if (
      event.button !== 0 ||
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey ||
      event.altKey ||
      event.defaultPrevented
    )
      return;
    const row =
      event.target instanceof Element
        ? event.target.closest<HTMLAnchorElement>("a[data-task-id]")
        : null;
    const workspace = row?.closest("[data-workspace-scroll]");
    if (!workspace || !row?.dataset.taskId) return;
    setPosition({
      key: pageKey,
      scope,
      page,
      id: row.dataset.taskId,
      top: row.getBoundingClientRect().top - workspace.getBoundingClientRect().top,
    });
  }
  const [initial] = useState<RestoreGoal | null>(() => {
    const target =
      saved.scope === scope && Number.isSafeInteger(saved.page) && saved.page > page
        ? saved.page
        : page;
    if (entry?.key === pageKey && entry.scope === scope && entry.page === target)
      return { scope, page: target, row: entry };
    return target > page ? { scope, page: target } : null;
  });
  const goal = requested ?? initial;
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
    const events = ["wheel", "keydown", "pointerdown", "touchstart", "focusin"];
    for (const event of events) window.addEventListener(event, stop, true);
    return () => {
      for (const event of events) window.removeEventListener(event, stop, true);
    };
  }, [active, goal, scope, page, setPage]);

  // 外壳先恢复标签的滚动距离，再按任务编号校正重排后的行位置。
  useEffect(() => {
    if (!goal || !active) {
      if (goal && goal.scope !== scope) setFinished(goal);
      setHint("");
      return;
    }
    if (query.isError) {
      setFinished(goal);
      return;
    }
    if (!query.data) return;
    if (page === goal.page) {
      if (goal.row && query.isFetching) return;
      const workspace = document.getElementById("app-workspace");
      if (workspace && goal.row) focusTaskRow(workspace, goal.row);
      if (
        workspace &&
        goal.offset !== undefined &&
        Number.isFinite(goal.offset) &&
        goal.offset >= 0
      )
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
  }, [active, goal, page, query, scope]);
  return { restoreHint: active ? hint : "", rememberRow };
}
