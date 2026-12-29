import type { Query, QueryClient } from "@tanstack/react-query";

import { externalServicesQueryKey } from "../api/externalServices";
import { queryKeys } from "../api/queryKeys";
import type { Snapshot } from "../api/session";
import type { TaskPage } from "../api/tasks";
import { compareDecimalStrings } from "../lib/utils";
import type { DomainEvent } from "./events";

interface InfiniteTaskPages {
  pages: TaskPage[];
  pageParams: readonly unknown[];
}

function eventIsNewer(event: DomainEvent, cachedUpdatedAt: string | null): boolean {
  if (cachedUpdatedAt === null) {
    return true;
  }
  return Date.parse(event.occurred_at) >= Date.parse(cachedUpdatedAt);
}

function patchTaskPage(page: TaskPage, event: DomainEvent & { topic: "task.updated" }): TaskPage {
  const items = page.items.map((task) => {
    if (task.id !== event.payload.task_id || !eventIsNewer(event, task.updated_at)) {
      return task;
    }
    return {
      ...task,
      state: event.payload.state,
      attempt_no: event.payload.attempt_no,
      progress: event.payload.progress,
      reason: event.payload.reason,
      updated_at: event.occurred_at,
    };
  });
  const changed = items.some((task, index) => task !== page.items[index]);
  return changed ? { ...page, items } : page;
}

function patchSnapshot(
  snapshot: Snapshot,
  event: DomainEvent & { topic: "task.updated" },
): Snapshot {
  const terminal = ["SUCCESS", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"].includes(
    event.payload.state,
  );
  const activeTasks = snapshot.active_tasks
    .map((task) => {
      if (task.id !== event.payload.task_id || !eventIsNewer(event, task.updated_at)) {
        return task;
      }
      return {
        ...task,
        state: event.payload.state,
        attempt_no: event.payload.attempt_no,
        progress: event.payload.progress,
        reason: event.payload.reason,
        updated_at: event.occurred_at,
      };
    })
    .filter((task) => !(task.id === event.payload.task_id && terminal));
  return { ...snapshot, active_tasks: activeTasks };
}

function isTaskPage(value: unknown): value is TaskPage {
  return (
    typeof value === "object" &&
    value !== null &&
    "items" in value &&
    Array.isArray(value.items) &&
    "next_cursor" in value
  );
}

function isInfiniteTaskPages(value: unknown): value is InfiniteTaskPages {
  return (
    typeof value === "object" &&
    value !== null &&
    "pages" in value &&
    Array.isArray(value.pages) &&
    value.pages.every(isTaskPage) &&
    "pageParams" in value
  );
}

function patchTaskCache(value: unknown, event: DomainEvent & { topic: "task.updated" }): unknown {
  if (isInfiniteTaskPages(value)) {
    return {
      ...value,
      pages: value.pages.map((page) => patchTaskPage(page, event)),
    };
  }
  return isTaskPage(value) ? patchTaskPage(value, event) : value;
}

type Prefix = readonly string[];
// 任务和预算只影响用量总计、账单明细，不触发凭据、运行配置及策略历史查询。
const usageKeys = [externalServicesQueryKey, [...externalServicesQueryKey, "usage"]] as const;

function matchesKey(query: Query, key: Prefix) {
  if (key.length === 1 && key[0] === externalServicesQueryKey[0] && query.queryKey.length !== 1)
    return false;
  return key.every((part, index) => query.queryKey[index] === part);
}

function refreshInBackground(query: Query) {
  const [resource, scope, kind] = query.queryKey;
  return (
    resource === "credentials" ||
    resource === "health" ||
    (resource === "live" && (scope === "detail" || kind === "playback"))
  );
}

function mergeRefresh(query: Query) {
  const [resource, scope] = query.queryKey;
  return (
    (resource === "tasks" && scope === "list") ||
    resource === "snapshot" ||
    (resource === "live" && scope === "detail") ||
    usageKeys.some((key) => matchesKey(query, key))
  );
}

function topicInvalidationKeys(event: DomainEvent): readonly Prefix[] {
  if (event.topic.startsWith("task.")) {
    const id = event.topic === "task.updated" ? event.payload.task_id : (event.object_id ?? "");
    return [
      queryKeys.tasks,
      queryKeys.task(id),
      queryKeys.attempts(id),
      queryKeys.snapshot,
      ...usageKeys,
    ];
  }
  if ("session_id" in event.payload && event.topic.startsWith("live.")) {
    const id = event.payload.session_id;
    const targets = [
      queryKeys.liveMonitors,
      ["live", "list"],
      ["live", "detail", id],
      ["live", id, "playback"],
      queryKeys.snapshot,
    ];
    if (
      event.topic === "live.started" ||
      event.topic === "live.ended" ||
      (event.topic === "live.recording.updated" && event.payload.session_state !== "ACTIVE")
    ) {
      return [...targets, ["creators"]];
    }
    return targets;
  }
  if (
    "content_id" in event.payload &&
    (event.topic.startsWith("transcript.") || event.topic.startsWith("timeline."))
  ) {
    return [["documents", event.payload.content_id], ["contents"]];
  }
  if (event.topic === "report.updated" || event.topic === "document.updated") {
    // 这些事件只携带资源 ID，没有可安全限定的内容 ID。
    return [["documents"], ["contents"]];
  }
  if (event.topic.startsWith("intelligence.") || event.topic.startsWith("verification.")) {
    return [["intelligence"], ["events"]];
  }
  if (event.topic.startsWith("research.")) {
    return [["research"]];
  }
  if (event.topic === "budget.threshold_reached") {
    return [["budget"], queryKeys.snapshot, ...usageKeys];
  }
  if (event.topic === "notification.created" || event.topic === "notification.updated") {
    return [queryKeys.notifications, queryKeys.snapshot];
  }
  if (event.topic === "creator.updated") {
    return [
      ["creators"],
      queryKeys.liveMonitors,
      ["live", "list"],
      ["live", "detail"],
      queryKeys.snapshot,
    ];
  }
  if (event.topic === "auth.updated") {
    return [queryKeys.credentials, queryKeys.liveMonitors];
  }
  if (event.topic === "system.updated") {
    return [queryKeys.health, queryKeys.snapshot];
  }
  return [["contents"]];
}

export class QueryEventBridge {
  readonly #queryClient: QueryClient;
  readonly #pending = new Map<string, Prefix>();
  readonly #trailing = new Set<Query>();
  #deferred: WeakSet<Query> | null = null;
  #flushTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(queryClient: QueryClient) {
    this.#queryClient = queryClient;
  }

  apply(event: DomainEvent): void {
    if (event.topic === "research.delta") {
      return;
    }
    if (event.topic === "task.updated") {
      this.#queryClient.setQueriesData<unknown>({ queryKey: queryKeys.tasks }, (value: unknown) =>
        value === undefined ? value : patchTaskCache(value, event),
      );
      // 局部事件不代表快照重查成功，尤其不能在失权后把旧费用重新显示出来。
      if (this.#queryClient.getQueryState(queryKeys.snapshot)?.status !== "error") {
        this.#queryClient.setQueryData<Snapshot>(queryKeys.snapshot, (snapshot) =>
          snapshot === undefined ? snapshot : patchSnapshot(snapshot, event),
        );
      }
      this.#queryClient.setQueryData(queryKeys.task(event.payload.task_id), (task: unknown) => {
        if (
          typeof task !== "object" ||
          task === null ||
          !("updated_at" in task) ||
          typeof task.updated_at !== "string" ||
          !eventIsNewer(event, task.updated_at)
        ) {
          return task;
        }
        return {
          ...task,
          state: event.payload.state,
          attempt_no: event.payload.attempt_no,
          progress: event.payload.progress,
          reason: event.payload.reason,
          updated_at: event.occurred_at,
        };
      });
    }
    this.#queueInvalidation(topicInvalidationKeys(event));
  }

  flushNow(): void {
    if (this.#flushTimer !== null) {
      clearTimeout(this.#flushTimer);
      this.#flushTimer = null;
    }
    const keys = Array.from(this.#pending.values());
    this.#pending.clear();
    const hidden = document.visibilityState === "hidden";
    const deferred = this.#deferred;
    if (!hidden) this.#deferred = null;
    if (!keys.length && (!deferred || hidden)) return;
    // 只记录当前缓存中的匹配项，后台停留再久也不积压历史任务 ID。
    const matches = (query: Query) =>
      (!hidden && deferred?.has(query)) || keys.some((key) => matchesKey(query, key));
    // 仅对当前匹配项补读一次。不要取消已开始的数据库快照，也不能漏掉在途事件。
    const immediate = new Set<Query>();
    for (const query of this.#queryClient.getQueryCache().findAll({ predicate: matches })) {
      if (hidden && !refreshInBackground(query)) {
        (this.#deferred ??= new WeakSet()).add(query);
        query.invalidate();
        continue;
      }
      if (query.state.fetchStatus !== "fetching" || !mergeRefresh(query)) {
        immediate.add(query);
        continue;
      }
      if (!query.promise || this.#trailing.has(query)) continue;
      this.#trailing.add(query);
      const refresh = () => {
        if (!this.#trailing.delete(query)) return;
        if (document.visibilityState === "hidden" && !refreshInBackground(query)) {
          (this.#deferred ??= new WeakSet()).add(query);
          query.invalidate();
          return;
        }
        void this.#queryClient.invalidateQueries(
          { predicate: (current) => current === query },
          { cancelRefetch: false },
        );
      };
      void query.promise.then(refresh, refresh);
    }
    if (immediate.size) {
      void this.#queryClient.invalidateQueries({ predicate: (query) => immediate.has(query) });
    }
  }

  dispose(): void {
    if (this.#flushTimer !== null) {
      clearTimeout(this.#flushTimer);
      this.#flushTimer = null;
    }
    this.#pending.clear();
    this.#trailing.clear();
    this.#deferred = null;
  }

  #queueInvalidation(keys: readonly Prefix[]): void {
    for (const key of keys) {
      if (key.length === 2 && key[1] === "") {
        continue;
      }
      this.#pending.set(JSON.stringify(key), key);
    }
    if (this.#flushTimer === null) {
      this.#flushTimer = setTimeout(() => {
        this.#flushTimer = null;
        this.flushNow();
      }, 120);
    }
  }
}

export function eventIdIsAfter(eventId: string, appliedEventId: string): boolean {
  return compareDecimalStrings(eventId, appliedEventId) > 0;
}
