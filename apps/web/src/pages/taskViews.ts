import { taskPeriods, type TaskPeriod } from "./taskFilters";
import { taskStateLabels } from "../components/taskStatus";
import {
  type TaskLayout,
  retiredState,
  taskKindGroups,
  taskKinds,
  taskStateFilterGroup,
  taskStateFilters,
  taskStatesForFilter,
} from "./taskPresentation";

export interface TaskView {
  state: string;
  kind: string;
  grouped: TaskLayout;
  period?: TaskPeriod;
}

export interface NamedTaskView extends TaskView {
  name: string;
}

const storageKey = "finintel.tasks.views.v1";
export const nameLimit = 24;

export const viewStates = new Map<string, string>([
  ...taskStateFilters.map(({ id, label }) => [id, id ? label : "全部状态"] as const),
  ["unrecovered", "未恢复失败"],
  ...taskStatesForFilter("active").map((state) => [state, taskStateLabels[state]] as const),
]);

const kinds = new Map<string, string>([["", "全部类型"]]);
for (const group of taskKindGroups) {
  kinds.set(group.id, group.label);
  for (const kind of group.kinds) kinds.set(kind, taskKinds[kind] ?? kind);
}

export function viewState(state: string, unrecovered: boolean) {
  if (unrecovered) return "unrecovered";
  if (retiredState(state)) return "PARTIAL_SUCCESS";
  return viewStates.has(state) ? state : taskStateFilterGroup(state);
}

export function viewSummary(view: TaskView) {
  return [
    retiredState(view.state) ? taskStateLabels.PARTIAL_SUCCESS : viewStates.get(view.state),
    kinds.get(view.kind),
    view.grouped === "content" ? "按内容" : view.grouped ? "按类型" : "平铺",
    ...(view.period ? [taskPeriods[view.period]] : []),
  ].join(" · ");
}

export function validName(name: string) {
  return name.length <= nameLimit && name.trim() === name && /^[\p{L}\p{N} ·_-]+$/u.test(name);
}

// 只登记视图名、可枚举的筛选与排版，地址、来源编号和搜索内容不进入个人视图。
function isView(value: unknown): value is NamedTaskView {
  if (!value || typeof value !== "object") return false;
  const { name, state, kind, grouped, period } = value as Partial<NamedTaskView>;
  return (
    Object.keys(value).length === (period === undefined ? 4 : 5) &&
    (period === undefined || (typeof period === "string" && Object.hasOwn(taskPeriods, period))) &&
    typeof name === "string" &&
    validName(name) &&
    typeof state === "string" &&
    (viewStates.has(state) || state === "PARTIAL_SUCCESS") &&
    typeof kind === "string" &&
    kinds.has(kind) &&
    (grouped === "content" || typeof grouped === "boolean")
  );
}

export function readViews(): NamedTaskView[] {
  try {
    const data: unknown = JSON.parse(localStorage.getItem(storageKey) ?? "[]");
    if (!Array.isArray(data)) return [];
    const seen = new Set<string>();
    return data
      .map((view: unknown) =>
        view && typeof view === "object" && "state" in view && retiredState(view.state)
          ? { ...view, state: "PARTIAL_SUCCESS" }
          : view,
      )
      .filter(isView)
      .filter(({ name }) => {
        if (seen.has(name)) return false;
        seen.add(name);
        return true;
      });
  } catch {
    return [];
  }
}

export function writeViews(previous: NamedTaskView[], next: NamedTaskView[]) {
  if (!next.every(isView)) return "当前选项不可保存，请选择支持的任务类型和状态。";
  if (JSON.stringify(readViews()) !== JSON.stringify(previous))
    return "个人视图已在其他窗口更改，请重新打开更多筛选。";
  try {
    localStorage.setItem(storageKey, JSON.stringify(next));
    return "";
  } catch {
    return "无法保存个人视图，请检查浏览器存储权限或剩余空间。";
  }
}
