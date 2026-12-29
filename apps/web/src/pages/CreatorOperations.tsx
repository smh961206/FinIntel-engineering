import { PanelHeading } from "../components/PanelHeader";
import { ChevronDown, ListChecks, History } from "lucide-react";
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
import { StatusBadge } from "../components/ui/badge";
import { formatBeijingTime } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { platform, root } from "./creatorConfig";

type Event = ApiSchemas["AfterLiveEvent"];
const actions = { disable: "关闭直播监控", deactivate: "停用博主", switch: "切换直播平台" };
const stages = { scheduled: "已安排", applied: "已执行", cancelled: "已取消", expired: "未执行" };
const outcomes = { scheduled: "待执行", applied: "已执行", cancelled: "已取消", expired: "未执行" };

type Appointment = {
  id: string;
  action: Event["action"];
  session_id: string;
  target_id: string | null;
  platform: Event["platform"];
  status: Event["status"];
  reason: Event["reason"];
  events: Event[];
};

function reason(event: Pick<Event, "reason">) {
  return event.reason === "target_unavailable"
    ? "目标账号已失效，请重新选择直播平台。"
    : "场次或监控设置已变化，请核对当前设置。";
}

function appointmentTitle(
  event: Pick<Event, "action" | "platform" | "target_id">,
  accounts: Account[],
) {
  const source = event.platform ? platform[event.platform] : null;
  if (event.action === "deactivate") return "全部场次结束后停用博主";
  if (event.action === "disable") return "本场结束后关闭直播监控" + (source ? " · " + source : "");
  const target = accounts.find((account) => account.id === event.target_id);
  const dest = target ? platform[target.platform] : null;
  if (source && dest) return "本场结束后从" + source + "切换直播平台至" + dest;
  if (dest) return "本场结束后切换直播平台至" + dest;
  return "本场结束后切换直播平台" + (source ? " · " + source : "");
}

function appointments(events: Event[]) {
  const groups: Appointment[] = [];
  for (const event of [...events].reverse()) {
    const current = groups.at(-1);
    if (
      current &&
      current.status === "scheduled" &&
      event.status !== "scheduled" &&
      current.session_id === event.session_id &&
      current.action === event.action &&
      current.target_id === event.target_id
    ) {
      current.events.push(event);
      current.status = event.status;
      current.reason = event.reason;
      current.platform = event.platform ?? current.platform;
      continue;
    }
    groups.push({
      id: event.id,
      action: event.action,
      session_id: event.session_id,
      target_id: event.target_id,
      platform: event.platform,
      status: event.status,
      reason: event.reason,
      events: [event],
    });
  }
  return groups.reverse();
}

export function AfterLiveNotice({ creator, accounts }: { creator: Creator; accounts: Account[] }) {
  const last = creator.after_live_history?.[0];
  if (!last || last.status !== "expired") return null;
  return (
    <p role="alert" className="rounded-md bg-danger/5 px-4 py-3 text-sm text-danger">
      {appointmentTitle(last, accounts)}未执行。{reason(last)}
    </p>
  );
}

export function OperationHistory({ creator, accounts }: { creator: Creator; accounts: Account[] }) {
  const events = creator.after_live_history;
  const groups = appointments(events ?? []);
  const pagination = usePagination(groups, "creator.history.page", creator.id, 10);
  if (!groups.length) return null;
  return (
    <section aria-label="本场结束后的安排" className="surface-panel overflow-clip text-sm">
      <details className="group/history">
        <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-4 py-3">
          <PanelHeading as="span" icon={History}>
            本场结束后的安排
          </PanelHeading>
          <span className="ml-auto text-xs tabular-nums text-secondary">
            最近 {groups.length} 次
          </span>
          <ChevronDown
            aria-hidden
            className="size-4 shrink-0 text-muted transition-transform group-open/history:rotate-180"
          />
        </summary>
        <p className="border-t border-border px-4 py-2 text-xs text-secondary">
          这里只记录确认下播后才会执行的安排。
        </p>
        <ol className="divide-y divide-border">
          {pagination.items.map((group) => (
            <li key={group.id} className="space-y-2 px-4 py-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="min-w-0 font-medium text-ink">
                  {appointmentTitle(group, accounts)}
                </span>
                <StatusBadge
                  tone={
                    group.status === "expired"
                      ? "danger"
                      : group.status === "applied"
                        ? "success"
                        : group.status === "scheduled"
                          ? "warning"
                          : "neutral"
                  }
                >
                  {outcomes[group.status]}
                </StatusBadge>
              </div>
              <ol className="space-y-1">
                {group.events.map((event) => (
                  <li
                    key={event.id}
                    className="flex flex-wrap items-center gap-x-3 text-xs text-secondary"
                  >
                    <span>{stages[event.status]}</span>
                    <time
                      dateTime={event.at}
                      title={formatBeijingTime(event.at, "exact")}
                      className="tabular-nums"
                    >
                      {formatBeijingTime(event.at)}
                    </time>
                  </li>
                ))}
              </ol>
              {group.status === "expired" && (
                <p className="text-xs text-secondary">{reason(group)}</p>
              )}
            </li>
          ))}
        </ol>
        <div className="border-t border-border px-4 py-2 empty:hidden">
          <Pagination sticky {...pagination.controls} />
        </div>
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
