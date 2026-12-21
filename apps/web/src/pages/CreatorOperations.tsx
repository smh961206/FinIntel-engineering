import { PanelHeading } from "../components/PanelHeader";
import { ListChecks, History } from "lucide-react";
import { Pagination } from "../components/Pagination";
import { usePagination } from "../lib/usePagination";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { isProblemError, type ApiSchemas } from "../api/client";
import { editCreator, selectLive, type Account, type Creator } from "../api/creators";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from "../components/ui/dialog";
import { formatBeijingTime } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { platform, root } from "./creatorConfig";

type Event = ApiSchemas["AfterLiveEvent"];
const actions = { disable: "关闭直播监控", deactivate: "停用博主", switch: "切换直播平台" };
const states = { scheduled: "已安排", applied: "执行成功", cancelled: "已取消", expired: "未执行" };

function reason(event: Event) {
  return event.reason === "target_unavailable"
    ? "目标账号已失效，请重新选择直播平台。"
    : "场次或监控设置已变化，请核对当前设置。";
}

export function OperationHistory({ creator, accounts }: { creator: Creator; accounts: Account[] }) {
  const events = creator.after_live_history;
  const last = events?.[0];
  const pagination = usePagination(events ?? [], "creator.history.page", creator.id, 10);
  if (!events || !last) return null;
  return (
    <section aria-label="下播操作记录" className="surface-panel px-4 py-3 text-sm">
      {last.status === "expired" && (
        <p role="alert" className="mb-2 text-danger">
          {actions[last.action]}未执行。{reason(last)}
        </p>
      )}
      <details>
        <summary className="cursor-pointer">
          <PanelHeading as="span" icon={History} className="inline-flex align-middle">
            下播操作记录 · 最近 {events.length} 条
          </PanelHeading>
        </summary>
        <ol className="mt-2 divide-y divide-border">
          {pagination.items.map((event) => {
            const target = accounts.find((account) => account.id === event.target_id);
            return (
              <li key={event.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2">
                <time dateTime={event.at} className="text-xs text-secondary">
                  {formatBeijingTime(event.at)}
                </time>
                <span>
                  {actions[event.action]}
                  {target && "至" + platform[target.platform]}
                </span>
                <span className={event.status === "expired" ? "text-danger" : "text-secondary"}>
                  {states[event.status]}
                </span>
                {event.status === "expired" && (
                  <span className="text-xs text-secondary">{reason(event)}</span>
                )}
              </li>
            );
          })}
        </ol>
        <Pagination sticky {...pagination.controls} />
      </details>
    </section>
  );
}

type Item = { row: Creator; accounts: Account[] | undefined };
type Mode = "disable" | "deactivate";
function skip({ row, accounts }: Item, mode: Mode) {
  if (mode === "disable" && accounts && !accounts.some((a) => a.live_enabled)) return "监控已关闭";
  if (mode === "deactivate" && !row.active) return "博主已停用";
  if (!accounts || (row.live_platform && !accounts.some((a) => a.platform === row.live_platform)))
    return "账号信息不完整";
  if (mode === "disable" && row.closing_session_id) return "等待下播确认，请单独安排";
  if (accounts.some((a) => a.recording_session_id)) return "正在录制，请单独处理";
  return null;
}

export function BatchManagement({ items }: { items: Item[] }) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<Mode>("disable");
  const [selection, setSelection] = useState<string[]>([]);
  const [preview, setPreview] = useState<Item[] | null>(null);
  const eligible = items.filter((item) => !skip(item, mode));
  const chosen = eligible.filter(({ row }) => selection.includes(row.id));
  const [processed, setProcessed] = useState(0);
  const batch = useMutation({
    onMutate: () => setProcessed(0),
    retry: false,
    mutationFn: async (targets: Item[]) => {
      const results = [];
      for (const { row } of targets) {
        try {
          if (mode === "disable") await selectLive(row, csrfToken, null);
          else await editCreator(row, csrfToken, { active: false });
          results.push({ row, error: null });
        } catch (error) {
          results.push({
            row,
            error: isProblemError(error) ? error.message : "请求未确认，请刷新核对。",
          });
        }
        setProcessed(results.length);
      }
      return results;
    },
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: root });
      void client.invalidateQueries({ queryKey: ["live"] });
    },
  });
  const results = batch.data;
  const count = results?.filter((r) => !r.error).length ?? 0;
  const resultPage = usePagination(results ?? [], "creator.batch.results.page", String(open), 10);
  const itemPage = usePagination(
    preview ?? items,
    "creator.batch.items.page",
    JSON.stringify([open, mode, !!preview]),
    10,
  );
  return (
    <Dialog
      open={open}
      onOpenChange={(value) => {
        if (batch.isPending) return;
        setOpen(value);
        if (!value) {
          setPreview(null);
          setSelection([]);
          batch.reset();
        }
      }}
    >
      <DialogTrigger asChild>
        <Button disabled={!items.length}>批量管理</Button>
      </DialogTrigger>
      <DialogContent variant="form">
        <DialogHeader>
          <DialogTitle icon={ListChecks}>
            {results ? "批量操作结果" : preview ? "确认批量" + actions[mode] + "？" : "批量管理"}
          </DialogTitle>
        </DialogHeader>
        <DialogBody>
          <DialogDescription>
            {results
              ? "成功 " + String(count) + " 项，未完成 " + String(results.length - count) + " 项。"
              : preview
                ? "将立即" +
                  actions[mode] +
                  "，中断所选博主的直播跟踪，取消已有下播安排，保留历史内容。"
                : "仅显示当前筛选中已加载的博主。正在录制的账号请单独处理。"}
          </DialogDescription>
          {results ? (
            <>
              <ul className="my-4 divide-y divide-border text-sm" role="status">
                {resultPage.items.map(({ row, error }) => (
                  <li key={row.id} className="flex flex-wrap justify-between gap-2 py-2">
                    <Link className="break-all text-accent" to={"/creators/" + row.id}>
                      {row.name}
                    </Link>
                    <span className={error ? "text-danger" : "text-success"}>
                      {error || "成功"}
                    </span>
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <>
              {!preview && (
                <div className="mt-4 flex flex-wrap gap-2">
                  {(["disable", "deactivate"] as const).map((value) => (
                    <Button
                      key={value}
                      size="compact"
                      aria-pressed={mode === value}
                      variant={mode === value ? "primary" : "secondary"}
                      onClick={() => {
                        setMode(value);
                        setSelection([]);
                      }}
                    >
                      {actions[value]}
                    </Button>
                  ))}
                </div>
              )}
              <div className="my-4 divide-y divide-border text-sm">
                {!preview && (
                  <label className="flex items-center gap-2 py-2 font-medium">
                    <input
                      type="checkbox"
                      disabled={!eligible.length}
                      checked={!!eligible.length && chosen.length === eligible.length}
                      onChange={(e) =>
                        setSelection(e.target.checked ? eligible.map((i) => i.row.id) : [])
                      }
                    />
                    全选可操作博主（{eligible.length}）
                  </label>
                )}
                {itemPage.items.map((item) => {
                  const { row, accounts } = item;
                  const issue = skip(item, mode);
                  return (
                    <label key={row.id} className="flex items-center gap-2 py-2">
                      {!preview && (
                        <input
                          type="checkbox"
                          aria-label={"选择" + row.name}
                          disabled={!!issue}
                          checked={!issue && selection.includes(row.id)}
                          onChange={(e) =>
                            setSelection(
                              e.target.checked
                                ? [...selection, row.id]
                                : selection.filter((id) => id !== row.id),
                            )
                          }
                        />
                      )}
                      <span className="min-w-0 flex-1 break-all">{row.name}</span>
                      <span className="text-xs text-secondary">
                        {issue ??
                          (accounts
                            ?.filter((a) => a.live_enabled)
                            .map((a) => platform[a.platform])
                            .join("、") ||
                            "直播监控未开启")}
                      </span>
                      {!issue && row.after_live && (
                        <span className="text-xs text-warning">将取消下播安排</span>
                      )}
                    </label>
                  );
                })}
              </div>
            </>
          )}
          {batch.isPending && preview && (
            <div className="mb-4 flex items-center gap-3 text-xs text-secondary">
              <progress
                aria-label="批量处理进度"
                className="h-1.5 min-w-0 flex-1 accent-accent"
                value={processed}
                max={preview.length}
              />
              <span className="tabular-nums">
                已处理 {processed} / {preview.length}
              </span>
            </div>
          )}
        </DialogBody>
        <DialogFooter className="block">
          <Pagination {...(results ? resultPage.controls : itemPage.controls)} />
          <div className="flex flex-wrap justify-end gap-2">
            {preview && !results && (
              <Button disabled={batch.isPending} onClick={() => setPreview(null)}>
                返回
              </Button>
            )}
            <Button
              disabled={batch.isPending}
              onClick={() => {
                setOpen(false);
                setPreview(null);
                setSelection([]);
                batch.reset();
              }}
            >
              {results ? "完成" : "取消"}
            </Button>
            {!results &&
              (preview ? (
                <Button
                  variant="danger"
                  loading={batch.isPending}
                  loadingLabel="处理中"
                  onClick={() => batch.mutate(preview)}
                >
                  {"确认" + actions[mode] + "（" + String(preview.length) + "）"}
                </Button>
              ) : (
                <Button
                  variant="primary"
                  disabled={!chosen.length}
                  onClick={() => setPreview(chosen)}
                >
                  下一步（{chosen.length}）
                </Button>
              ))}
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
