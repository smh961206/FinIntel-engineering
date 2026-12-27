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
  overview: boolean;
  onApply: (view: TaskView) => void;
}

export function TaskFilterViews({ current, overview, onApply }: Props) {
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
      <DialogContent>
        <DialogHeader>
          <DialogTitle icon={SlidersHorizontal}>更多筛选</DialogTitle>
          <DialogDescription>
            {overview
              ? "来自总览，仅限进行中任务。应用视图会保留搜索词。"
              : "应用后保留当前搜索词、直播场次和分片。"}
          </DialogDescription>
        </DialogHeader>
        <ViewEditor
          key={key}
          current={current}
          overview={overview}
          onApply={(view) => {
            onApply(view);
            setOpen(false);
          }}
        />
      </DialogContent>
    </Dialog>
  );
}

function ViewEditor({ current, overview, onApply }: Props) {
  const nameInput = useRef<HTMLInputElement>(null);
  const [draft, setDraft] = useState(current);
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
      : [...views, { ...draft, name: title }];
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
        <SegmentedControl
          label="列表布局"
          options={[
            [true, "分组"],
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
            仅在本浏览器保存名称、状态、类型和布局。请勿在名称中填写敏感信息。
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
                      disabled={blocked}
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
        <Button variant="primary" onClick={() => onApply(draft)}>
          应用筛选
        </Button>
      </DialogFooter>
    </>
  );
}
