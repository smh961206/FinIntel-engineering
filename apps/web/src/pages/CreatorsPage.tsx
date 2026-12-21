import { OperationHistory } from "./CreatorOperations";
import { isProblemError } from "../api/client";
import { DetailSkeleton } from "../components/Loading";
import { InlineLoading, RefreshLine } from "../components/ui/skeleton";
import { DetailNotFound } from "../components/DetailNotFound";
import { stopRecording } from "../api/recordingStop";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RadioTower, Pencil, Power, Layers3, CircleHelp, Workflow } from "lucide-react";
import { PanelHeading } from "../components/PanelHeader";
import { useEffect, useId, useState } from "react";
import { DetailPageHeader } from "../components/DetailPageHeader";
import { Link, useLocation, useParams } from "react-router-dom";
import {
  creatorDetail,
  editCreator,
  setLiveMonitor,
  saveLiveAI,
  setAfterLive,
  setPublications,
  type Account,
  type Creator,
} from "../api/creators";
import { getHealth, runtimeMode } from "../api/session";
import { queryKeys } from "../api/queryKeys";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { PlatformHeader } from "./CreatorPlatform";
import { useTabState } from "../stores/tabState";
import {
  Dialog,
  DialogClose,
  DialogTrigger,
  DialogTitle,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
} from "../components/ui/dialog";
import { cn, formatBeijingTime } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { platform, root, roomErrorMessage } from "./creatorConfig";
import { Avatar, StateBadge, Failure } from "./creatorUi";
import { ReadFailure } from "../components/ReadFailure";
import { BindForm, RoomBinding } from "./CreatorBinding";
import { ManagementAction } from "./CreatorManagement";
import { CreatorDirectory } from "./CreatorDirectory";

const binding = {
  UNRESOLVED: "未绑定",
  RESOLVING: "解析中",
  VERIFIED: "已绑定",
  UNKNOWN: "状态未知",
  INVALID: "标识无效",
  CONFLICT: "归属冲突",
};
function PlatformHeading({ updating }: { updating: boolean }) {
  const tipId = useId();
  const [open, setOpen] = useState(false);
  return (
    <div className="relative flex items-center gap-1">
      <PanelHeading icon={Layers3} className="text-sm">
        平台账号
      </PanelHeading>
      <div onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}>
        <button
          type="button"
          className="grid size-7 cursor-help place-items-center rounded-md text-muted hover:bg-surface-muted hover:text-accent focus-visible:text-accent"
          aria-label="监控设置说明"
          aria-describedby={tipId}
          onFocus={() => setOpen(true)}
          onBlur={() => setOpen(false)}
          onClick={(event) => {
            event.currentTarget.focus();
            setOpen(true);
          }}
          onKeyDown={(event) => {
            if (event.key === "Escape") setOpen(false);
          }}
        >
          <CircleHelp aria-hidden className="size-4" />
        </button>
        <div
          id={tipId}
          role="tooltip"
          hidden={!open}
          className="absolute left-0 top-full z-20 w-max max-w-full rounded-lg border border-border bg-surface px-3 py-2 text-xs leading-5 text-ink shadow-lg"
        >
          作品监控和直播监控均可按平台独立开启或关闭。
        </div>
      </div>
      {updating && <InlineLoading className="ml-auto text-xs" label="正在更新设置" />}
    </div>
  );
}

type LiveAI = NonNullable<Account["live_ai"]>;
const initialAI: LiveAI = {
  revision: 0,
  asr: false,
  correction: false,
  reading: false,
  session_cny: "0",
  day_cny: "0",
  month_cny: "0",
};
const stages = [
  ["asr", "转写"],
  ["correction", "校对"],
  ["reading", "语义分段"],
] as const;
const periods = [
  ["session_cny", "单场"],
  ["day_cny", "单日"],
  ["month_cny", "单月"],
] as const;

function LiveAISettings({
  account,
  disabled,
  onSave,
}: {
  account: Account;
  disabled: boolean;
  onSave: (settings: LiveAI) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const current = account.live_ai ?? initialAI;
  const [draft, setDraft] = useState<LiveAI | null>(null);
  const value = draft ?? current;
  const verified = account.room_binding_state === "VERIFIED";
  const invalid = periods.some(
    ([key]) =>
      !/^(0|[1-9][0-9]{0,7})(\.[0-9]{1,8})?$/.test(value[key]) ||
      (value.asr && !/[1-9]/.test(value[key])),
  );
  const label = platform[account.platform];
  return (
    <details
      onToggle={(event) => setExpanded(event.currentTarget.open)}
      className="mx-3 mb-3 border-t border-border text-sm @[360px]/account:mx-5"
    >
      <summary className="cursor-pointer py-3 font-medium">
        <PanelHeading as="span" icon={Workflow} className="inline-flex align-middle">
          直播自动处理
        </PanelHeading>
        <span className="ml-2 text-xs font-normal text-secondary">
          {stages
            .filter(([key]) => current[key])
            .map(([, name]) => name)
            .join(" · ") || "未开启"}
        </span>
      </summary>
      {expanded && (
        <fieldset className="min-w-0 space-y-3 pb-2" disabled={disabled}>
          <legend className="sr-only">{label}直播自动处理</legend>
          <div className="flex flex-wrap gap-x-4 gap-y-2">
            {stages.map(([key, name]) => (
              <button
                type="button"
                key={key}
                role="switch"
                aria-label={label + "自动" + name}
                aria-checked={value[key]}
                disabled={key === "asr" ? !verified && !value.asr : !value.asr}
                className="flex min-h-9 items-center gap-2 disabled:opacity-50"
                onClick={() =>
                  setDraft(
                    key === "asr" && value.asr
                      ? { ...value, asr: false, correction: false, reading: false }
                      : { ...value, [key]: !value[key] },
                  )
                }
              >
                <SwitchTrack checked={value[key]} />
                {name}
              </button>
            ))}
          </div>
          <div className="rounded-md bg-surface-muted/65 p-3">
            <p className="mb-2 text-xs font-medium">账号预算上限（元）</p>
            <div className="grid gap-2 @[295px]/account:grid-cols-3">
              {periods.map(([key, name]) => (
                <label key={key} className="min-w-0 text-xs text-secondary">
                  {name}
                  <Input
                    className="mt-1 px-2 tabular-nums"
                    aria-label={label + name + "预算"}
                    inputMode="decimal"
                    value={value[key]}
                    onChange={(event) => setDraft({ ...value, [key]: event.target.value })}
                  />
                </label>
              ))}
            </div>
            {invalid && (
              <p className="mt-2 text-xs text-warning">请填写三个正数，最多 8 位整数、8 位小数。</p>
            )}
          </div>
          <p className="text-xs leading-5 text-secondary">
            {!verified ? "请先核验直播间。" : !account.live_enabled ? "直播监控未开启。" : ""}
            仅处理开启后的新直播，需已授权的后台服务。三个阶段共享预算，按北京时间结算。关闭转写也会关闭校对和分段，录制不受影响。
          </p>
          <div className="flex flex-wrap justify-end gap-2">
            {draft && (
              <Button type="button" size="compact" onClick={() => setDraft(null)}>
                取消
              </Button>
            )}
            <Button
              variant="primary"
              type="button"
              size="compact"
              disabled={!draft || invalid || (value.asr && !verified)}
              onClick={() => onSave(value)}
            >
              保存自动处理
            </Button>
          </div>
        </fieldset>
      )}
    </details>
  );
}

function SwitchTrack({ checked }: { checked: boolean }) {
  return (
    <span
      aria-hidden
      className={cn(
        "order-last inline-flex h-5 w-9 shrink-0 items-center rounded-full p-0.5 transition-colors peer-focus-visible:ring-2 peer-focus-visible:ring-accent peer-focus-visible:ring-offset-2",
        checked ? "bg-accent" : "bg-muted/50",
      )}
    >
      <span
        className={cn(
          "size-4 rounded-full bg-white shadow-sm transition-transform",
          checked && "translate-x-4",
        )}
      />
    </span>
  );
}

function Profile({ id }: { id: string }) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const health = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => getHealth(signal),
  });
  const mode = health.isSuccess && health.data.status === "ok" ? runtimeMode(health.data) : null;
  const connected = mode === "auth";
  const detail = useQuery({
    queryKey: [...root, "detail", id],
    queryFn: ({ signal }) => creatorDetail(id, signal),
    refetchInterval: 30000,
  });
  const { hash } = useLocation();
  const selected = detail.data?.accounts.find((account) => hash === "#account-" + account.id)?.id;
  useEffect(() => {
    if (!selected) return;
    const card = document.getElementById("account-" + selected);
    card?.focus({ preventScroll: true });
    card?.scrollIntoView({ block: "nearest" });
  }, [selected]);
  const [switchTarget, setSwitchTarget] = useState<{
    creator: Creator;
    account: Account;
    session: string | null | undefined;
  } | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [draft, setDraft] = useState<{ base: Creator; name: string } | null>(null);
  const change = useMutation({
    mutationFn: (save: () => Promise<Creator | Account>) => save(),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: root });
      setDraft(null);
      void client.invalidateQueries({ queryKey: ["live"] });
    },
  });
  const reload = () => {
    change.reset();
    setDraft(null);
    void detail.refetch();
  };
  if (isProblemError(detail.error) && detail.error.status === 404) {
    return <DetailNotFound backTo="/creators" />;
  }
  if (!detail.data)
    return (
      <div className="@container space-y-5">
        {detail.isPending ? (
          <DetailSkeleton label="正在读取博主详情" layout="creator" />
        ) : (
          <ReadFailure
            name="博主详情"
            message={isProblemError(detail.error) ? detail.error.message : undefined}
            retrying={detail.isFetching}
            retry={reload}
          />
        )}
      </div>
    );
  const { creator, accounts } = detail.data;
  const recordings = accounts.flatMap((row) =>
    row.recording_session_id ? [row.recording_session_id] : [],
  );
  const recording = recordings[0];
  const activeSessions = new Set(
    accounts.flatMap((row) => (row.active_session_id ? [row.active_session_id] : [])),
  );
  const plan = creator.after_live;
  const target = accounts.find((account) => account.id === plan?.target_id);
  const sessionId = creator.active_session_id ?? creator.closing_session_id;
  const closing = !!switchTarget?.account.closing_session_id;
  const canManage = connected && creator.active;
  const name = draft?.name ?? creator.name;
  const locked = change.isPending || detail.isError;
  const disabled = locked || !!draft;
  const reloadingName = !!draft && detail.isFetching && (change.isError || detail.isError);
  const refreshName = async () => {
    const result = await detail.refetch();
    if (result.isSuccess) {
      setDraft((current) => current && { ...current, base: result.data.creator });
      change.reset();
    }
  };
  return (
    <div className="@container space-y-5">
      <DetailPageHeader
        title={creator.name}
        avatar={<Avatar creator={creator} accounts={accounts} large />}
        edit={
          <Dialog
            open={!!draft}
            onOpenChange={(open) => {
              if (change.isPending || reloadingName) return;
              change.reset();
              setDraft(open ? { base: creator, name: creator.name } : null);
            }}
          >
            <DialogTrigger asChild>
              <Button
                size="iconCompact"
                variant="ghost"
                aria-label="编辑博主名称"
                title="编辑博主名称"
                disabled={locked}
              >
                <Pencil aria-hidden />
              </Button>
            </DialogTrigger>
            <DialogContent
              variant="form"
              onEscapeKeyDown={(event) => {
                if (event.isComposing) event.preventDefault();
              }}
            >
              <DialogHeader>
                <DialogTitle icon={Pencil}>修改博主名称</DialogTitle>
              </DialogHeader>
              {draft && (
                <form
                  className="flex min-h-0 flex-1 flex-col"
                  onSubmit={(event) => {
                    event.preventDefault();
                    if (name.trim() && name.trim() !== draft.base.name && !locked && !reloadingName)
                      change.mutate(() =>
                        editCreator(draft.base, csrfToken, { name: name.trim() }),
                      );
                  }}
                >
                  <DialogBody>
                    <DialogDescription className="break-all">
                      当前名称：{creator.name}
                    </DialogDescription>
                    <label className="grid gap-2 text-sm font-medium">
                      博主名称
                      <Input
                        value={name}
                        maxLength={120}
                        required
                        disabled={locked || reloadingName}
                        onChange={(event) => setDraft({ ...draft, name: event.target.value })}
                      />
                    </label>
                    <Failure
                      error={change.error ?? detail.error}
                      retrying={detail.isFetching}
                      reload={() => void refreshName()}
                    />
                  </DialogBody>
                  <DialogFooter>
                    <DialogClose asChild>
                      <Button type="button" disabled={change.isPending || reloadingName}>
                        取消
                      </Button>
                    </DialogClose>
                    <Button
                      variant="primary"
                      type="submit"
                      loading={change.isPending}
                      loadingLabel="保存中"
                      disabled={
                        !name.trim() || name.trim() === draft.base.name || locked || reloadingName
                      }
                    >
                      保存名称
                    </Button>
                  </DialogFooter>
                </form>
              )}
            </DialogContent>
          </Dialog>
        }
        status={<StateBadge active={creator.active} />}
        actions={
          <>
            <Dialog open={confirming} onOpenChange={setConfirming}>
              <DialogTrigger asChild>
                <Button
                  className="@max-[32rem]:h-8 @max-[32rem]:gap-1 @max-[32rem]:px-2 @max-[32rem]:text-xs"
                  aria-label={creator.active ? "停用博主" : "启用博主"}
                  title={creator.active ? "停用博主" : "启用博主"}
                  disabled={disabled}
                >
                  <Power aria-hidden />
                  {creator.active ? "停用" : "启用"}
                </Button>
              </DialogTrigger>
              <DialogContent variant="confirm">
                <DialogHeader>
                  <DialogTitle icon={Power}>{creator.active ? "停用" : "启用"}博主？</DialogTitle>
                </DialogHeader>
                <DialogBody>
                  <DialogDescription className="break-all">
                    「{creator.name}」
                    {creator.active &&
                      recording &&
                      (recordings.length > 1
                        ? "立即停用将先停止两个平台的录制并保存已录内容。"
                        : "立即停用将先停止本场录制并保存已录内容。")}
                    {plan && "立即停用会取消已有安排。"}
                    {creator.active
                      ? "停用后会保留账号、监控设置和历史记录，可随时重新启用。"
                      : "启用后可继续绑定和管理平台账号。"}
                  </DialogDescription>
                </DialogBody>
                <DialogFooter>
                  <DialogClose asChild>
                    <Button>取消</Button>
                  </DialogClose>
                  {creator.active && sessionId && !plan && (
                    <Button
                      disabled={disabled}
                      onClick={() => {
                        setConfirming(false);
                        change.mutate(() =>
                          setAfterLive(creator, csrfToken, {
                            session_id: sessionId,
                            action: "deactivate",
                          }),
                        );
                      }}
                    >
                      {activeSessions.size > 1 ? "全部场次结束后停用" : "本场结束后停用"}
                    </Button>
                  )}
                  <Button
                    variant={creator.active ? "danger" : "primary"}
                    disabled={disabled}
                    onClick={() => {
                      setConfirming(false);
                      change.mutate(async () => {
                        if (creator.active) {
                          const results = await Promise.allSettled(
                            recordings.map((id) => stopRecording(id, csrfToken)),
                          );
                          const failed = results.find((result) => result.status === "rejected");
                          if (failed?.status === "rejected") throw failed.reason;
                        }
                        return editCreator(creator, csrfToken, { active: !creator.active });
                      });
                    }}
                  >
                    {creator.active ? (recording ? "停止录制并停用" : "确认停用") : "确认启用"}
                  </Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
            <Button asChild variant="secondary" size="compact">
              <Link to={`/glossary/${creator.id}`}>专用词库</Link>
            </Button>
            <ManagementAction creator={creator} recording={recording} disabled={disabled} />
          </>
        }
      >
        <span className="hidden @sm:inline">
          {creator.active
            ? "创建于 " + formatBeijingTime(creator.created_at).slice(0, 10)
            : "档案已停用，保留平台设置"}
          <span className="mx-2 text-muted">·</span>
        </span>
        {accounts.length} 个平台账号
      </DetailPageHeader>
      <Dialog
        open={!!switchTarget}
        onOpenChange={(open) => {
          if (!open) setSwitchTarget(null);
        }}
      >
        <DialogContent variant="confirm">
          <DialogHeader>
            <DialogTitle icon={RadioTower}>关闭直播监控？</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>
              {closing
                ? "本场正在等待下播确认或封存，为保证录像和正常关场状态，暂不能立即关闭监控。"
                : switchTarget?.session
                  ? "立即操作会停止录制并保留已录内容。"
                  : switchTarget?.account.active_session_id
                    ? "立即操作会中断当前直播跟踪。"
                    : "操作立即生效，已录内容会保留。"}
              {plan
                ? closing
                  ? "已有待执行安排，可关闭弹窗后撤销。"
                  : "立即操作会取消已有安排。"
                : (switchTarget?.account.active_session_id || closing) &&
                  "选择本场结束后执行，当前监控保持不变。"}
            </DialogDescription>
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button>取消</Button>
            </DialogClose>
            {switchTarget &&
              (switchTarget.account.active_session_id || switchTarget.account.closing_session_id) &&
              !plan && (
                <Button
                  disabled={disabled}
                  onClick={() => {
                    const { account, creator: owner } = switchTarget;
                    const scheduledSession =
                      account.closing_session_id ?? account.active_session_id;
                    if (!scheduledSession) return;
                    setSwitchTarget(null);
                    change.mutate(() =>
                      setAfterLive(owner, csrfToken, {
                        session_id: scheduledSession,
                        action: "disable",
                      }),
                    );
                  }}
                >
                  本场结束后关闭
                </Button>
              )}
            {!closing && (
              <Button
                variant="danger"
                disabled={disabled}
                onClick={() => {
                  if (!switchTarget) return;
                  const { session, account } = switchTarget;
                  setSwitchTarget(null);
                  change.mutate(async () => {
                    if (session) await stopRecording(session, csrfToken);
                    return setLiveMonitor(account, csrfToken);
                  });
                }}
              >
                {switchTarget?.session ? "停止录制并关闭" : "立即关闭"}
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
      {!draft && detail.isError && (
        <ReadFailure
          name="博主详情"
          stale={!(isProblemError(detail.error) && detail.error.forbidden)}
          message={isProblemError(detail.error) ? detail.error.message : undefined}
          retrying={detail.isFetching}
          retry={reload}
        />
      )}
      {!draft && <Failure error={change.error} retrying={detail.isFetching} reload={reload} />}
      {plan && (
        <section
          aria-label="待执行操作"
          className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-accent-soft px-4 py-3 text-sm"
        >
          <div>
            <p className="font-medium">
              {plan.action === "deactivate" ? "全部场次结束后" : "本场结束后"}
              {plan.action === "deactivate"
                ? "停用博主"
                : plan.action === "disable"
                  ? "关闭直播监控"
                  : "切换直播平台至" + (target ? platform[target.platform] : "原定账号")}
            </p>
            <p className="mt-1 text-xs text-secondary">
              待执行 · 确认下播后自动生效，关闭页面不影响执行。
            </p>
          </div>
          <Button
            size="compact"
            disabled={disabled}
            onClick={() =>
              change.mutate(() =>
                setAfterLive(creator, csrfToken, { session_id: plan.session_id, action: "cancel" }),
              )
            }
          >
            撤销安排
          </Button>
        </section>
      )}
      <OperationHistory creator={creator} accounts={accounts} />
      <section className="relative space-y-3">
        <PlatformHeading updating={change.isPending && !draft} />
        <RefreshLine active={detail.isRefetching && !change.isPending} />
        {!accounts.length ? <p className="text-sm text-secondary">尚未绑定平台账号</p> : null}
        <div
          className={cn(
            "grid items-start gap-3 @[800px]:gap-4",
            accounts.length > 0 &&
              (creator.active || accounts.length > 1) &&
              "@[496px]:grid-cols-2",
          )}
        >
          {accounts.map((account) => (
            <article
              key={account.id}
              id={"account-" + account.id}
              tabIndex={-1}
              className={cn(
                "surface-panel @container/account flex min-w-0 flex-col scroll-m-4 text-sm focus:outline-none focus:ring-2 focus:ring-accent",
                selected === account.id && "ring-1 ring-accent/50",
              )}
            >
              <PlatformHeader account={account}>
                <ManagementAction
                  creator={creator}
                  account={account}
                  replace
                  disabled={disabled || !creator.active || !connected}
                />
                <ManagementAction creator={creator} account={account} disabled={disabled} />
              </PlatformHeader>
              <div className="mx-3 mb-2 space-y-2 rounded-lg bg-surface-muted/65 px-3 py-2.5 @max-[340px]/account:mx-2 @max-[340px]/account:px-2 @max-[270px]/account:mx-1 @max-[270px]/account:px-1 @[360px]/account:mx-5">
                <RoomBinding
                  key={account.revision}
                  account={account}
                  status={binding[account.room_binding_state]}
                  canManage={canManage}
                  disabled={disabled}
                />
                {account.room_binding_state !== "VERIFIED" && account.room_error_code ? (
                  <p className="break-all text-xs text-warning">
                    {roomErrorMessage(account, canManage)}
                  </p>
                ) : null}
              </div>
              <div
                role="group"
                aria-label={platform[account.platform] + "监控设置"}
                className="grid gap-y-1 gap-x-2 px-3 pb-2 @max-[268px]/account:[&>*]:gap-1 @max-[268px]/account:[&>*]:px-0 @[240px]/account:grid-cols-2 @[360px]/account:gap-x-4 @[360px]/account:px-5"
              >
                <label className="relative inline-flex min-h-10 cursor-pointer items-center justify-between gap-2 rounded-md px-2 hover:bg-surface-muted has-disabled:opacity-50">
                  <input
                    type="checkbox"
                    aria-label={platform[account.platform] + "作品监控"}
                    className="peer absolute inset-0 z-10 size-full cursor-pointer opacity-0 disabled:cursor-not-allowed"
                    checked={account.publication_enabled}
                    disabled={disabled}
                    onChange={() => change.mutate(() => setPublications(account, csrfToken))}
                  />
                  <SwitchTrack checked={account.publication_enabled} />
                  作品监控
                </label>
                <button
                  type="button"
                  aria-pressed={account.live_enabled}
                  aria-label={account.live_enabled ? "关闭直播监控" : "开启直播监控"}
                  title={account.live_enabled ? "关闭直播监控" : "开启直播监控"}
                  className="inline-flex min-h-10 cursor-pointer items-center justify-between gap-2 rounded-md px-2 hover:bg-surface-muted disabled:cursor-not-allowed disabled:opacity-50"
                  disabled={disabled || (!creator.active && !account.live_enabled)}
                  onClick={() =>
                    account.live_enabled &&
                    (account.recording_session_id ||
                      account.active_session_id ||
                      account.closing_session_id)
                      ? setSwitchTarget({ creator, account, session: account.recording_session_id })
                      : change.mutate(() => setLiveMonitor(account, csrfToken))
                  }
                >
                  <SwitchTrack checked={account.live_enabled} />
                  直播监控
                </button>
              </div>
              <LiveAISettings
                key={account.id + "-" + String(account.live_ai?.revision ?? 0)}
                account={account}
                disabled={disabled}
                onSave={(value) => change.mutate(() => saveLiveAI(account, csrfToken, value))}
              />
            </article>
          ))}
          {creator.active && (
            <BindForm
              key={id}
              mode={health.isPending ? undefined : mode}
              creator={creator}
              accounts={accounts}
              disabled={disabled}
            />
          )}
        </div>
      </section>
      {!creator.active && <p className="text-sm text-secondary">启用博主后可添加平台账号。</p>}
    </div>
  );
}

export function CreatorsPage() {
  const { id } = useParams();
  const [search, setSearch] = useTabState("creators.search", "");
  const [filter, setFilter] = useTabState("creators.filter", "全部");
  return id ? (
    <Profile key={id} id={id} />
  ) : (
    <CreatorDirectory search={search} filter={filter} setSearch={setSearch} setFilter={setFilter} />
  );
}
