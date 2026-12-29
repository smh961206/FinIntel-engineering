import { isComposingKey } from "../lib/isComposingKey";
import { AfterLiveNotice, OperationHistory } from "./CreatorOperations";
import { isProblemError } from "../api/client";
import { DetailSkeleton } from "../components/Loading";
import { InlineLoading, RefreshLine } from "../components/ui/skeleton";
import { DetailNotFound } from "../components/DetailNotFound";
import { recordingStopState, RecordingStopError, stopRecording } from "../api/recordingStop";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RadioTower, Pencil, Power, Layers3 } from "lucide-react";
import { SectionHeading } from "../components/SectionHeading";
import { useEffect, useState } from "react";
import { DetailPageHeader } from "../components/DetailPageHeader";
import { Link, useLocation, useParams } from "react-router-dom";
import {
  creatorDetail,
  editCreator,
  setLiveMonitor,
  setAfterLive,
  setPublications,
  type Account,
  type Creator,
} from "../api/creators";
import { getHealth, runtimeMode } from "../api/session";
import { queryKeys } from "../api/queryKeys";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { SwitchTrack } from "../components/ui/switch-track";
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
import { platform, publicationMonitorNotice, root, roomErrorMessage } from "./creatorConfig";
import { Avatar, StateBadge, Failure, CreatorLiveProvider } from "./creatorUi";
import { ReadFailure } from "../components/ReadFailure";
import { AccountAuthorization, BindForm, RoomBinding } from "./CreatorBinding";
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

type StopResult = {
  session: string;
  name: string;
  state: "已封存" | "待确认" | "封存失败" | "仍在录制";
};

function confirmationScope(creator: Creator, accounts: Account[]) {
  return JSON.stringify([
    creator.revision,
    accounts
      .map((a) => [
        a.id,
        a.revision,
        a.active_session_id,
        a.recording_session_id,
        a.closing_session_id,
      ])
      .sort(),
  ]);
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
  const bindSelected =
    hash === "#bind" &&
    detail.data?.creator.active &&
    !detail.data.accounts.length &&
    !health.isPending;
  useEffect(() => {
    if (!selected && !bindSelected) return;
    const card = document.getElementById(selected ? "account-" + selected : "bind");
    const target = bindSelected ? (card?.querySelector("input") ?? card) : card;
    target?.focus({ preventScroll: true });
    card?.scrollIntoView({ block: "nearest" });
  }, [selected, bindSelected]);
  const [switchTarget, setSwitchTarget] = useState<{
    creator: Creator;
    account: Account;
    session: string | null | undefined;
  } | null>(null);
  const [confirmation, setConfirmation] = useState("");
  const [results, setResults] = useState<StopResult[]>([]);
  const [checking, setChecking] = useState(false);
  const setConfirming = (open: boolean) =>
    setConfirmation(
      open && detail.data ? confirmationScope(detail.data.creator, detail.data.accounts) : "",
    );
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
  const scopeChanged = !!confirmation && confirmation !== confirmationScope(creator, accounts);
  const unresolved = results.some((r) => r.state === "待确认" || r.state === "封存失败");
  const verifyStops = async () => {
    setChecking(true);
    try {
      const next = await Promise.all(
        results.map(async (r): Promise<StopResult> => {
          if (r.state === "已封存") return r;
          const state = await recordingStopState(r.session).catch(() => undefined);
          return {
            ...r,
            state:
              state === "STOPPED"
                ? "已封存"
                : state === "ACTIVE"
                  ? "仍在录制"
                  : state === "FAILED"
                    ? "封存失败"
                    : "待确认",
          };
        }),
      );
      setResults(next);
      await detail.refetch();
    } finally {
      setChecking(false);
    }
  };
  const deactivate = async () => {
    if (creator.active && recording) {
      const current = await creatorDetail(id, AbortSignal.timeout(10000));
      if (confirmationScope(current.creator, current.accounts) !== confirmation) {
        void detail.refetch();
        throw new RecordingStopError("账号或录制范围已变化，未提交停录。请重新核对。");
      }
      const receipts = await Promise.all(
        accounts.flatMap((a) => {
          const session = a.recording_session_id;
          if (!session) return [];
          const previous = results.find((r) => r.session === session);
          if (previous && previous.state !== "仍在录制") return [Promise.resolve(previous)];
          const name = platform[a.platform] + " · #" + session.slice(0, 8);
          return [
            stopRecording(session, csrfToken).then<StopResult, StopResult>(
              () => ({ session, name, state: "已封存" }),
              (error: unknown) => ({
                session,
                name,
                state: error instanceof RecordingStopError && error.failed ? "封存失败" : "待确认",
              }),
            ),
          ];
        }),
      );
      setResults([
        ...results.filter((r) => r.state === "已封存" && !recordings.includes(r.session)),
        ...receipts,
      ]);
      void client.invalidateQueries({ queryKey: ["live"] });
      if (receipts.some((r) => r.state !== "已封存")) {
        void detail.refetch();
        throw new RecordingStopError("博主未停用。请先核对各平台封存结果，不要重复停录。");
      }
    }
    return editCreator(creator, csrfToken, { active: !creator.active });
  };
  const locked = change.isPending || detail.isError || checking;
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
                if (isComposingKey(event)) event.preventDefault();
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
            <Dialog open={!!confirmation} onOpenChange={setConfirming}>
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
                  {creator.active && sessionId && !plan && (
                    <p className="text-sm text-accent">建议下播后停用，保留本场录制。</p>
                  )}
                  {creator.active &&
                    accounts.map(
                      (a) =>
                        a.recording_session_id && (
                          <p className="text-sm" key={a.id}>
                            {platform[a.platform]} · #{a.recording_session_id.slice(0, 8)} ·{" "}
                            {results.find((r) => r.session === a.recording_session_id)?.state ??
                              "录制中"}
                          </p>
                        ),
                    )}
                  {scopeChanged && <p role="alert">账号或场次已变化，请关闭后重新核对。</p>}
                </DialogBody>
                <DialogFooter>
                  <DialogClose asChild>
                    <Button>取消</Button>
                  </DialogClose>
                  {creator.active && sessionId && !plan && (
                    <Button
                      variant="primary"
                      disabled={disabled || scopeChanged}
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
                    disabled={disabled || scopeChanged || (creator.active && unresolved)}
                    onClick={() => {
                      setConfirming(false);
                      if (!creator.active) setResults([]);
                      change.mutate(deactivate);
                    }}
                  >
                    {creator.active ? (recording ? "停止录制并停用" : "确认停用") : "确认启用"}
                  </Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
            <Button
              asChild
              variant="secondary"
              className="@max-[32rem]:h-8 @max-[32rem]:gap-1 @max-[32rem]:px-2 @max-[32rem]:text-xs"
            >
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
              {switchTarget && (
                <span className="mb-2 block break-all font-medium text-ink">
                  {switchTarget.creator.name} · {platform[switchTarget.account.platform]}账号
                </span>
              )}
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
      {results.length > 0 && !detail.isError && (
        <div role="status" className="flex flex-wrap items-center gap-3 text-sm">
          {results.map((r) => (
            <span key={r.session}>
              {r.name} · {r.state}
            </span>
          ))}
          {unresolved && (
            <Button size="compact" loading={checking} onClick={() => void verifyStops()}>
              核对封存结果
            </Button>
          )}
        </div>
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
      <AfterLiveNotice creator={creator} accounts={accounts} />
      <section aria-label="平台账号" className="relative space-y-2">
        <SectionHeading
          icon={Layers3}
          title="平台账号"
          helpLabel="监控设置说明"
          description="作品监控和直播监控均可按平台独立开启或关闭。"
        >
          {change.isPending && !draft && <InlineLoading className="text-xs" label="正在更新设置" />}
        </SectionHeading>
        <RefreshLine active={detail.isRefetching && !change.isPending} />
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
              <PlatformHeader account={account} active={creator.active}>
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
                {canManage && <AccountAuthorization account={account} />}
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
                    aria-describedby={"publication-setting-" + account.id}
                    className="peer absolute inset-0 z-10 size-full cursor-pointer opacity-0 disabled:cursor-not-allowed"
                    checked={account.publication_enabled}
                    disabled={disabled}
                    onChange={() => change.mutate(() => setPublications(account, csrfToken))}
                  />
                  <SwitchTrack checked={account.publication_enabled} />
                  <span className="text-left">
                    作品监控
                    <span
                      id={"publication-setting-" + account.id}
                      className="block text-balance text-xs text-muted"
                    >
                      {account.publication_enabled ? publicationMonitorNotice : "仅保存设置"}
                    </span>
                  </span>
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
        {!creator.active && (
          <div
            className={cn(
              "text-sm text-secondary",
              !accounts.length && "surface-panel space-y-1 p-4",
            )}
          >
            {!accounts.length && <p className="font-medium text-ink">尚未绑定平台账号</p>}
            <p className="text-xs">启用博主后可添加平台账号。</p>
          </div>
        )}
      </section>
      <OperationHistory creator={creator} accounts={accounts} />
    </div>
  );
}

export function CreatorsPage() {
  const { id } = useParams();
  const [search, setSearch] = useTabState("creators.search", "");
  const [filter, setFilter] = useTabState("creators.filter", "全部");
  return (
    <CreatorLiveProvider>
      {id ? (
        <Profile key={id} id={id} />
      ) : (
        <CreatorDirectory
          search={search}
          filter={filter}
          setSearch={setSearch}
          setFilter={setFilter}
        />
      )}
    </CreatorLiveProvider>
  );
}
