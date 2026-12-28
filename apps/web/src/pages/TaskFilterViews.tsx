import { ArrowDown, ArrowUp, Bookmark, Pencil, SlidersHorizontal, Trash2 } from "lucide-react";
import { useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "../components/ui/dialog";
import { Input } from "../components/ui/input";
import { SegmentedControl } from "../components/ui/segmented-control";
import { Select } from "../components/ui/select";
import { TaskFilterFields } from "./TaskFilterFields";
import { readTaskFilters, type TaskFilters } from "./taskFilters";
import { maxTaskSequence, readSequenceFilter } from "./live/sessionTasks";
import { taskKindGroups, taskKinds } from "./taskPresentation";
import {
  nameLimit,
  readViews,
  validName,
  viewStates,
  viewSummary,
  writeViews,
  type NamedTaskView,
  type TaskView,
} from "./taskViews";

export function TaskKindOptions() {
  return (
    <>
      <option value="">全部类型</option>
      {taskKindGroups.map((group) => (
        <optgroup key={group.id} label={group.label}>
          <option value={group.id}>全部{group.label}</option>
          {group.kinds.map((value) => (
            <option key={value} value={value}>
              {taskKinds[value]}
            </option>
          ))}
        </optgroup>
      ))}
    </>
  );
}

interface Props {
  current: TaskView;
  filters: TaskFilters;
  overview: boolean;
  pinnedPrompt?: boolean;
  // 未核实场次时不展示分片输入。null 表示已核实且不限制分片。
  sequence: number | null | undefined;
  onApply: (view: TaskView, sequence?: number | null, filters?: TaskFilters) => void;
}

export function TaskFilterViews({
  current,
  overview,
  sequence,
  filters,
  onApply,
  pinnedPrompt = false,
}: Props) {
  const { key } = useLocation();
  const [open, setOpen] = useState(false);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button size="compact" variant="ghost" className="px-1.5 pointer-coarse:min-h-11">
          <SlidersHorizontal aria-hidden />
          更多筛选
        </Button>
      </DialogTrigger>
      <DialogContent data-mobile-sheet="">
        <DialogHeader>
          <DialogTitle icon={SlidersHorizontal}>更多筛选</DialogTitle>
          <DialogDescription>
            {overview
              ? "来自总览，仅限进行中任务。应用视图会保留搜索词。"
              : "应用后保留搜索词和来源范围。"}
          </DialogDescription>
        </DialogHeader>
        <ViewEditor
          key={key}
          current={current}
          filters={filters}
          overview={overview}
          pinnedPrompt={pinnedPrompt}
          sequence={sequence}
          onApply={(view, target, fields) => {
            onApply(view, target, fields);
            setOpen(false);
          }}
        />
      </DialogContent>
    </Dialog>
  );
}

function ViewEditor({
  current,
  overview,
  sequence,
  filters,
  onApply,
  pinnedPrompt = false,
}: Props) {
  const nameInput = useRef<HTMLInputElement>(null);
  const [draft, setDraft] = useState(current);
  const [fields, setFields] = useState(filters);
  const validated = readTaskFilters(new URLSearchParams(fields));
  const [typedSlice, setSlice] = useState<string | null>(null);
  const slice = typedSlice ?? sequence?.toString() ?? "";
  const selected = readSequenceFilter(slice);
  const invalid = sequence !== undefined && slice !== "" && selected === null;
  function apply(view: TaskView) {
    if (!invalid && validated)
      onApply(view, sequence === undefined ? undefined : selected, validated);
  }
  const [views, setViews] = useState(readViews);
  const [name, setName] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [removing, setRemoving] = useState<string | null>(null);
  const [error, setError] = useState("");
  function commit(next: NamedTaskView[]) {
    const failure = writeViews(views, next);
    setError(failure);
    if (failure) return false;
    setViews(next);
    return true;
  }
  function save() {
    const title = name.trim();
    if (!validName(title)) return setError("名称可使用文字、数字、空格、间隔号、短横线和下划线。");
    if (views.some((v) => v.name === title && title !== editing))
      return setError("已有同名视图，请换个名称。");
    const next = editing
      ? views.map((v) => (v.name === editing ? { ...v, name: title } : v))
      : [...views, { ...draft, name: title, ...(fields.period ? { period: fields.period } : {}) }];
    if (commit(next)) {
      setName("");
      setEditing(null);
    }
  }
  function move(index: number, delta: number) {
    const next = views.slice();
    const [row] = next.splice(index, 1);
    if (!row) return;
    next.splice(index + delta, 0, row);
    commit(next);
  }
  return (
    <>
      <DialogBody>
        <div className="grid gap-3 text-sm sm:grid-cols-2">
          <label className="grid min-w-0 gap-1">
            任务状态
            <Select
              className="w-full"
              disabled={overview}
              value={draft.state}
              onChange={(event) => setDraft({ ...draft, state: event.target.value })}
            >
              {current.state === "PARTIAL_SUCCESS" && (
                <option value="PARTIAL_SUCCESS">待核验</option>
              )}
              {[...viewStates].map(([id, label]) => (
                <option key={id} value={id}>
                  {label}
                </option>
              ))}
            </Select>
          </label>
          <label className="grid min-w-0 gap-1">
            任务类型
            <Select
              className="w-full truncate"
              value={draft.kind}
              onChange={(event) => setDraft({ ...draft, kind: event.target.value })}
            >
              <TaskKindOptions />
            </Select>
          </label>
        </div>
        <TaskFilterFields pinnedPrompt={pinnedPrompt} value={fields} onChange={setFields} />
        {sequence !== undefined && (
          <div className="space-y-1">
            <div className="flex items-center gap-2 text-sm">
              <label className="flex min-w-0 flex-1 items-center gap-3">
                <span className="shrink-0">本场分片</span>
                <Input
                  type="text"
                  inputMode="numeric"
                  autoComplete="off"
                  className="min-w-0"
                  aria-invalid={invalid}
                  aria-describedby="task-sequence-hint"
                  value={slice}
                  onChange={(event) => setSlice(event.target.value)}
                  placeholder="全部分片"
                />
              </label>
              {slice !== "" && (
                <Button variant="ghost" size="compact" onClick={() => setSlice("")}>
                  清除分片
                </Button>
              )}
            </div>
            <p
              id="task-sequence-hint"
              role={invalid ? "alert" : undefined}
              className={invalid ? "text-xs text-danger" : "text-xs text-secondary"}
            >
              {invalid
                ? `请输入 0～${maxTaskSequence} 的整数，或清空查看本场全部分片。`
                : "包含覆盖该分片的分段任务。分片序号不保存到个人视图。"}
            </p>
          </div>
        )}
        <SegmentedControl
          label="列表布局"
          options={[
            ["content", "按内容"],
            [true, "按类型"],
            [false, "平铺"],
          ]}
          value={draft.grouped}
          onChange={(grouped) => setDraft({ ...draft, grouped })}
        />
        <section aria-label="个人视图" className="space-y-2 border-t border-border pt-3">
          <h3 className="flex items-center gap-2 text-sm font-semibold">
            <Bookmark aria-hidden className="size-4 text-accent" />
            个人视图
          </h3>
          <p className="text-xs leading-5 text-secondary">
            仅在本浏览器保存名称、状态、类型、布局和相对日期。其他条件沿用当前筛选。请勿在名称中填写敏感信息。
          </p>
          <form
            className="flex min-w-0 items-center gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              save();
            }}
          >
            <Input
              ref={nameInput}
              aria-label="视图名称"
              className="min-w-0"
              autoComplete="off"
              maxLength={nameLimit}
              value={name}
              onChange={(event) => {
                setName(event.target.value);
                setError("");
              }}
              placeholder={editing ? "新的名称" : "视图名称"}
            />
            {editing && (
              <Button
                size="compact"
                variant="ghost"
                type="button"
                onClick={() => {
                  setName("");
                  setEditing(null);
                  setError("");
                }}
              >
                取消
              </Button>
            )}
            <Button type="submit" disabled={!name.trim()}>
              {editing ? "改名" : "保存视图"}
            </Button>
          </form>
          {error && (
            <p role="alert" className="text-xs text-danger">
              {error}
            </p>
          )}
          {views.length > 0 && (
            <ul className="divide-y divide-border">
              {views.map((view, index) => {
                const blocked = overview && view.state !== "" && view.state !== "active";
                return (
                  <li key={view.name} className="flex flex-wrap items-center gap-1 py-2">
                    <button
                      type="button"
                      title={blocked ? "总览仅支持进行中或不限状态的视图" : "应用此视图"}
                      aria-label={"应用视图 " + view.name}
                      disabled={blocked || invalid}
                      className="min-h-11 min-w-0 flex-1 basis-52 rounded-control p-1.5 text-left wrap-anywhere hover:bg-surface-muted disabled:text-muted"
                      onClick={() => onApply(view)}
                    >
                      <span className="block text-sm font-medium text-accent">{view.name}</span>
                      <span className="block text-xs text-secondary">
                        {viewSummary(view)}
                        {blocked && " · 与总览范围冲突"}
                      </span>
                    </button>
                    {removing === view.name ? (
                      <div className="flex flex-wrap items-center gap-1 text-xs">
                        <span>仅删除本机视图</span>
                        <Button size="compact" onClick={() => setRemoving(null)}>
                          取消删除
                        </Button>
                        <Button
                          size="compact"
                          variant="danger"
                          onClick={() => {
                            if (commit(views.filter((v) => v !== view))) setRemoving(null);
                          }}
                        >
                          确认删除
                        </Button>
                      </div>
                    ) : (
                      <div className="ml-auto flex pointer-coarse:[&_button]:size-11">
                        <Button
                          size="iconCompact"
                          variant="ghost"
                          title="上移"
                          aria-label={"上移 " + view.name}
                          disabled={index === 0}
                          onClick={() => move(index, -1)}
                        >
                          <ArrowUp aria-hidden />
                        </Button>
                        <Button
                          size="iconCompact"
                          variant="ghost"
                          title="下移"
                          aria-label={"下移 " + view.name}
                          disabled={index === views.length - 1}
                          onClick={() => move(index, 1)}
                        >
                          <ArrowDown aria-hidden />
                        </Button>
                        <Button
                          size="iconCompact"
                          variant="ghost"
                          title="改名"
                          aria-label={"改名 " + view.name}
                          onClick={() => {
                            setRemoving(null);
                            setError("");
                            setEditing(view.name);
                            setName(view.name);
                            nameInput.current?.focus();
                          }}
                        >
                          <Pencil aria-hidden />
                        </Button>
                        <Button
                          size="iconCompact"
                          variant="ghost"
                          title="删除"
                          aria-label={"删除 " + view.name}
                          onClick={() => {
                            setEditing(null);
                            setName("");
                            setRemoving(view.name);
                            setError("");
                          }}
                        >
                          <Trash2 aria-hidden />
                        </Button>
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </section>
      </DialogBody>
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="ghost">关闭面板</Button>
        </DialogClose>
        <Button variant="primary" disabled={invalid || !validated} onClick={() => apply(draft)}>
          应用筛选
        </Button>
      </DialogFooter>
    </>
  );
}
