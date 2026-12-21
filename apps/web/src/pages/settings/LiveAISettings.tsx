import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleAlert, CircleCheck, Save, Settings2, Workflow } from "lucide-react";
import { useTabState } from "../../stores/tabState";
import { useSaveShortcut } from "../../lib/useSaveShortcut";
import { Link } from "react-router-dom";

import { isProblemError } from "../../api/client";
import type { Account, Creator } from "../../api/creators";
import { getLiveAI, saveLiveAI, type LiveAI, type LiveAIPolicy } from "../../api/liveAI";
import { SectionHeading } from "../../components/SectionHeading";
import { ReadFailure } from "../../components/ReadFailure";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { SegmentedControl } from "../../components/ui/segmented-control";
import { InlineLoading } from "../../components/ui/skeleton";
import { Switch } from "../../components/ui/switch-track";
import { useSession } from "../../session/SessionProvider";

const stages = [
  ["asr", "转写"],
  ["correction", "校对"],
  ["reading", "语义分段"],
  ["timeline", "实时主题时间轴"],
  ["summary", "下播整场总结"],
] as const;
const periods = [
  ["session_cny", "单场"],
  ["day_cny", "单日"],
  ["month_cny", "单月"],
] as const;
const modes = [
  [true, "继承全局"],
  [false, "独立配置"],
] as const;

type Profile = { creator: Creator; accounts: Account[] };
type Draft = { base: LiveAIPolicy; inherit: boolean; settings: LiveAI };

function initial(base: LiveAIPolicy): Draft {
  return {
    base,
    inherit: "custom" in base && base.custom === null,
    settings: "custom" in base ? (base.custom ?? base.global_policy.settings) : base.settings,
  };
}

function units(input: string) {
  const [integer, fraction = ""] = input.split(".");
  return BigInt((integer ?? "0") + fraction.padEnd(8, "0"));
}

function invalidReserve(value: LiveAI) {
  if (invalidBudget(value, "session_cny")) return false;
  const reserve = value.summary_reserve_cny ?? "0";
  return (
    !/^(0|[1-9][0-9]{0,7})(\.[0-9]{1,8})?$/.test(reserve) ||
    (Number(reserve) > 0 && (!value.summary || units(reserve) >= units(value.session_cny)))
  );
}

function hasChanges(edit: Draft) {
  const original = initial(edit.base);
  return (
    edit.inherit !== original.inherit ||
    (!edit.inherit &&
      ((edit.settings.summary_reserve_cny ?? "0") !==
        (original.settings.summary_reserve_cny ?? "0") ||
        [...stages, ...periods].some(([key]) => edit.settings[key] !== original.settings[key])))
  );
}

const row =
  "grid items-center gap-2 py-4 @[640px]/policy:grid-cols-[6.5rem_minmax(0,1fr)] @[640px]/policy:gap-4";

function InheritedSummary({ value }: { value: LiveAI }) {
  return (
    <div className={row}>
      <span className="font-medium">当前配置</span>
      <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-secondary">
        <span className="text-ink">
          {stages
            .filter(([key]) => value[key])
            .map(([, name]) => name)
            .join(" · ") || "未开启"}
        </span>
        {periods.map(([key, name]) => (
          <span key={key} className="tabular-nums">
            {name} ¥{value[key]}
          </span>
        ))}
        {value.summary && <span>其中下播预留 ¥{value.summary_reserve_cny ?? "0"}</span>}
      </div>
    </div>
  );
}

function invalidBudget(value: LiveAI, key: (typeof periods)[number][0]) {
  return (
    !/^(0|[1-9][0-9]{0,7})(\.[0-9]{1,8})?$/.test(value[key]) ||
    (value.asr && !/[1-9]/.test(value[key]))
  );
}
function ProcessingFields({
  value,
  invalid,
  update,
}: {
  value: LiveAI;
  invalid: boolean;
  update: (value: LiveAI) => void;
}) {
  return (
    <>
      <div className={row}>
        <span className="font-medium">处理阶段</span>
        <div
          role="group"
          aria-label="处理阶段"
          className="grid gap-x-4 gap-y-1 @[352px]/policy:grid-cols-2 @[552px]/policy:grid-cols-3 @[840px]/policy:flex @[840px]/policy:justify-between"
        >
          {stages.map(([key, name]) => (
            <Switch
              key={key}
              label={"自动" + name}
              disabled={key !== "asr" && !value.asr}
              checked={value[key]}
              className="flex min-h-9 cursor-pointer items-center justify-between gap-2 rounded-md px-1 whitespace-nowrap hover:bg-surface-muted disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:bg-transparent @[352px]/policy:justify-start @[840px]/policy:gap-3"
              onChange={() =>
                update(
                  key === "asr" && value.asr
                    ? {
                        ...value,
                        asr: false,
                        correction: false,
                        reading: false,
                        timeline: false,
                        summary: false,
                        summary_reserve_cny: "0",
                      }
                    : key === "summary" && value.summary
                      ? { ...value, summary: false, summary_reserve_cny: "0" }
                      : { ...value, [key]: !value[key] },
                )
              }
            >
              {name}
            </Switch>
          ))}
        </div>
      </div>
      <div className={row}>
        <span className="self-start font-medium">每位博主（元）</span>
        <div className="min-w-0 space-y-2">
          <div className="grid gap-3 @[370px]/policy:grid-cols-3">
            {periods.map(([key, name]) => (
              <label
                key={key}
                className="grid min-w-0 items-center gap-1.5 text-secondary @max-[370px]/policy:grid-cols-[3rem_minmax(0,1fr)]"
              >
                {name}
                <Input
                  className="tabular-nums"
                  aria-label={name + "预算"}
                  inputMode="decimal"
                  aria-invalid={invalidBudget(value, key)}
                  value={value[key]}
                  onChange={(event) => update({ ...value, [key]: event.target.value })}
                />
              </label>
            ))}
          </div>
          {invalid && (
            <p role="alert" className="text-xs text-warning">
              预算最多 8 位整数、8 位小数。开启转写时三项都须大于 0。
            </p>
          )}
          <p className="text-xs leading-5 text-secondary">
            五阶段共享单场额度。每位博主单独计算，日、月用量按北京时间跨平台累计，仍受系统总预算限制。
          </p>
        </div>
      </div>
      {value.summary && (
        <div className={row}>
          <label className="grid gap-1 text-sm font-medium">
            下播预留（元）
            <Input
              aria-label="下播预留（元）"
              inputMode="decimal"
              value={value.summary_reserve_cny ?? "0"}
              aria-invalid={invalidReserve(value)}
              onChange={(e) => update({ ...value, summary_reserve_cny: e.target.value })}
            />
          </label>
          <div className="space-y-1 text-xs leading-5 text-secondary">
            {invalidReserve(value) ? (
              <p role="alert" className="text-warning">
                请输入小于单场预算的非负金额，最多 8 位小数。
              </p>
            ) : (
              <p className="font-medium text-ink">
                {Number(value.summary_reserve_cny ?? 0) > 0
                  ? "下播重建和总结优先使用预留部分，也可使用本场其他余额。"
                  : "当前不预留，下播总结使用本场剩余额度。"}
              </p>
            )}
            <p>
              预留包含在单场预算内，不增加总额，也不占用系统或博主的日月额度。关闭下播总结会清零。
            </p>
          </div>
        </div>
      )}
    </>
  );
}

export function LiveAISettings({ profile, disabled }: { profile?: Profile; disabled?: boolean }) {
  const creatorId = profile?.creator.id;
  const queryKey = ["live-ai", creatorId ?? "global"];
  const client = useQueryClient();
  const { csrfToken } = useSession();
  const [draft, setDraft] = useTabState<Draft | null>("live-ai-draft", null);
  const saveButton = useSaveShortcut();
  const query = useQuery({
    queryKey,
    queryFn: ({ signal }) => getLiveAI(creatorId, signal),
    refetchInterval: 30000,
  });
  const save = useMutation({
    mutationKey: ["save-draft", "live-ai-draft"],
    mutationFn: (edit: Draft) =>
      saveLiveAI(creatorId, csrfToken, edit.base, edit.inherit ? null : edit.settings),
    onSuccess: async (saved) => {
      await client.cancelQueries({ queryKey });
      client.setQueryData(queryKey, saved);
      setDraft(null);
      if (!profile)
        void client.invalidateQueries({
          queryKey: ["live-ai"],
          predicate: (q) => q.queryKey[1] !== "global",
        });
    },
  });
  if (query.isPending) return <InlineLoading label="读取直播自动处理设置" />;
  if (!query.data || (query.isError && isProblemError(query.error) && query.error.forbidden))
    return (
      <ReadFailure
        name="直播自动处理设置"
        retrying={query.isFetching}
        retry={() => void query.refetch()}
      />
    );
  const edit = draft ?? initial(query.data);
  const { base, inherit, settings } = edit;
  const value = inherit && "global_policy" in base ? base.global_policy.settings : settings;
  const dirty = hasChanges(edit);
  const invalid = !inherit && periods.some(([key]) => invalidBudget(value, key));
  const update = (next: Draft) => {
    save.reset();
    setDraft(hasChanges(next) ? next : null);
  };
  const cancel = () => {
    setDraft(null);
    save.reset();
  };
  const ready = profile?.accounts.some(
    (a) => a.live_enabled && a.room_binding_state === "VERIFIED",
  );
  const notice = !profile
    ? null
    : !profile.creator.active
      ? "博主已停用，恢复后才会自动处理。"
      : !ready && value.asr
        ? "暂无已核验且开启直播监控的账号。"
        : null;
  return (
    <section aria-label="直播自动处理" className="@container/policy space-y-2 text-sm">
      <SectionHeading
        icon={Workflow}
        title={profile ? "直播自动处理" : "每位博主的默认直播处理设置"}
        helpLabel="直播自动处理说明"
        description="仅处理开启后的新直播，需后台授权、直播间核验和直播监控。关闭转写会关闭其余阶段，录制不受影响。"
      >
        {!profile && (
          <Button asChild size="compact">
            <Link to="/settings/providers">系统总预算</Link>
          </Button>
        )}
        {profile && (
          <Button asChild size="compact">
            <Link to="/settings/live-ai">
              <Settings2 aria-hidden />
              全局设置
            </Link>
          </Button>
        )}
      </SectionHeading>
      {query.isRefetchError && (
        <ReadFailure
          name="直播自动处理设置"
          stale
          retrying={query.isFetching}
          retry={() => void query.refetch()}
        />
      )}
      <fieldset
        className="surface-panel min-w-0 divide-y divide-border px-3 @[740px]/policy:px-4"
        disabled={disabled || save.isPending}
      >
        {profile && (
          <div className={row}>
            <span className="font-medium">配置来源</span>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
              <SegmentedControl
                label="直播自动处理配置来源"
                options={modes}
                value={inherit}
                onChange={(next) => {
                  if (inherit !== next) update({ ...edit, inherit: next });
                }}
              />
              {inherit && dirty ? (
                <span className="text-xs text-warning">保存后将清除该博主的独立配置。</span>
              ) : (
                <span className="text-xs text-secondary">
                  {inherit ? "跟随全局设置更新" : "该博主的所有平台共用此配置"}
                </span>
              )}
            </div>
          </div>
        )}
        {inherit ? (
          <InheritedSummary value={value} />
        ) : (
          <ProcessingFields
            value={value}
            invalid={invalid}
            update={(next) => update({ ...edit, settings: next })}
          />
        )}
        {save.isError && (
          <div role="alert" className="flex flex-wrap items-center gap-2 py-3 text-xs text-danger">
            {isProblemError(save.error) ? save.error.message : "未能确认保存结果，请重新加载。"}
            <Button
              size="compact"
              loading={query.isFetching}
              onClick={() => {
                void query.refetch().then((res) => {
                  if (res.isSuccess) cancel();
                });
              }}
            >
              重新加载
            </Button>
          </div>
        )}
        {(notice || dirty || !inherit || save.isSuccess) && (
          <div className="flex flex-wrap items-center justify-between gap-3 py-3">
            {notice && (
              <p className="flex items-center gap-1.5 text-xs leading-5 text-warning">
                <CircleAlert aria-hidden className="size-4 shrink-0" />
                {notice}
              </p>
            )}
            <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
              {save.isSuccess && (
                <span role="status" className="inline-flex items-center gap-1 text-xs text-success">
                  <CircleCheck aria-hidden className="size-4" />
                  设置已保存
                </span>
              )}
              {dirty && (
                <>
                  <span className="text-xs text-warning" role="status">
                    未保存修改
                  </span>
                  <Button type="button" size="compact" onClick={cancel}>
                    取消
                  </Button>
                </>
              )}
              {(dirty || !inherit) && (
                <Button
                  variant="primary"
                  type="button"
                  size="compact"
                  loading={save.isPending}
                  ref={saveButton}
                  disabled={
                    !dirty || invalid || (!inherit && invalidReserve(value)) || query.isError
                  }
                  onClick={() => save.mutate(edit)}
                >
                  <Save aria-hidden />
                  {profile ? "保存自动处理" : "保存全局设置"}
                </Button>
              )}
            </div>
          </div>
        )}
      </fieldset>
    </section>
  );
}
