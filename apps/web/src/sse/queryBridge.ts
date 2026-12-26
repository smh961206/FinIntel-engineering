import type { QueryClient } from "@tanstack/react-query";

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

function topicInvalidationKeys(event: DomainEvent): readonly (readonly string[])[] {
  if (event.topic.startsWith("task.")) {
    const id = event.topic === "task.updated" ? event.payload.task_id : (event.object_id ?? "");
    return [
      queryKeys.tasks,
      queryKeys.task(id),
      queryKeys.attempts(id),
      queryKeys.snapshot,
      ["external-services"],
    ];
  }
  if (event.topic.startsWith("live.")) {
    if (
      event.topic === "live.started" ||
      event.topic === "live.ended" ||
      (event.topic === "live.recording.updated" && event.payload.session_state !== "ACTIVE")
    ) {
      return [["live"], ["creators"], queryKeys.snapshot];
    }
    return [["live"], queryKeys.snapshot];
  }
  if (
    event.topic.startsWith("transcript.") ||
    event.topic.startsWith("timeline.") ||
    event.topic === "report.updated" ||
    event.topic === "document.updated"
  ) {
    return [["documents"], ["contents"]];
  }
  if (event.topic.startsWith("intelligence.") || event.topic.startsWith("verification.")) {
    return [["intelligence"], ["events"]];
  }
  if (event.topic.startsWith("research.")) {
    return [["research"]];
  }
  if (event.topic === "budget.threshold_reached") {
    return [["budget"], queryKeys.snapshot, ["external-services"]];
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
  readonly #pending = new Set<string>();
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
      this.#queryClient.setQueryData<Snapshot>(queryKeys.snapshot, (snapshot) =>
        snapshot === undefined ? snapshot : patchSnapshot(snapshot, event),
      );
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
    for (const value of this.#pending) {
      const key = JSON.parse(value) as string[];
      void this.#queryClient.invalidateQueries({ queryKey: key });
    }
    this.#pending.clear();
  }

  dispose(): void {
    if (this.#flushTimer !== null) {
      clearTimeout(this.#flushTimer);
      this.#flushTimer = null;
    }
    this.#pending.clear();
  }

  #queueInvalidation(keys: readonly (readonly string[])[]): void {
    for (const key of keys) {
      if (key.length === 2 && key[1] === "") {
        continue;
      }
      this.#pending.add(JSON.stringify(key));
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
