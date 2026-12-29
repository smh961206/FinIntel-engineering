import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Navigate, useLocation, useSearchParams } from "react-router-dom";
import { type ApiSchemas, ProblemError } from "../../api/client";
import {
  getRuntimeSettings,
  publishRuntimeSetting,
  runtimeSettingsKey,
  type RuntimeSettingKey,
  type RuntimeSettingWrite,
} from "../../api/system";
import { PanelLoading } from "../../components/Loading";
import { ReadFailure } from "../../components/ReadFailure";
import { readServiceTarget } from "../../components/settingsNavigation";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { useSaveShortcut } from "../../lib/useSaveShortcut";
import { formatBeijingTime, newIdempotencyKey } from "../../lib/utils";
import { useSession } from "../../session/SessionProvider";
import { Disclosure, SectionTitle, SettingGroup, SettingRow, StateText } from "./SettingsUi";
import { useOverview, useSystemSnapshot } from "./systemQueries";

const labels = {
  poll_seconds: {
    title: "开播检测间隔",
    unit: "秒",
    impact:
      "只调整已离线房间的下次检测。间隔越长，发现开播可能越晚。直播中和平台限频时仍按原规则检查。",
    applies: "从下次确认离线后使用",
  },
  asr_per_session: {
    title: "同时转写的音频",
    unit: "段",
    impact:
      "每场直播同时处理的音频段数。只影响后续接单，调高会增加同时发出的请求，仍受总并发和服务限额约束。",
    applies: "从下一次转写接单时使用",
  },
  ai_retries: {
    title: "分析失败后重试",
    unit: "次",
    impact:
      "只影响新建的直播分析任务。费用待核实或请求结果不明时不会重发，进行中的任务沿用原设置。",
    applies: "新建的直播分析任务将使用此值",
  },
} as const;
type Rule = ApiSchemas["RuntimeSetting"];
type Editor = {
  key: RuntimeSettingKey;
  value: string;
  revision: number;
  token: string;
  restore: boolean;
};
type Result = { text: string; warning: boolean };

export function RuntimePage() {
  const [params] = useSearchParams();
  const location = useLocation();
  const navigationState: unknown = location.state;
  const target = readServiceTarget(params);
  if (target)
    return (
      <Navigate to={"/settings/providers?service=" + target} state={navigationState} replace />
    );
  return <RuntimeWorkspace />;
}

function RuntimeWorkspace() {
  const { csrfToken, isCurrentSession } = useSession();
  const client = useQueryClient();
  const settings = useQuery({
    queryKey: runtimeSettingsKey,
    queryFn: ({ signal }) => getRuntimeSettings(signal),
    retry: false,
  });
  const overview = useOverview();
  const limits = overview.data?.limits;
  const { snapshot } = useSystemSnapshot();
  const active = snapshot?.live_sessions.filter((s) => s.recording_state === "RECORDING").length;
  const [editor, setEditor] = useState<Editor>();
  const [locked, setLocked] = useState(false);
  const [result, setResult] = useState<Result>();
  const trigger = useRef<HTMLButtonElement | null>(null);
  const saveButton = useSaveShortcut();
  function closeEditor() {
    setEditor(undefined);
    requestAnimationFrame(() => trigger.current?.focus());
  }
  const mutation = useMutation({
    mutationKey: runtimeSettingsKey,
    mutationFn: ({ body, token }: { body: RuntimeSettingWrite; token: string }) =>
      publishRuntimeSetting(body, csrfToken, token),
    retry: false,
    onSuccess: async (saved, { body }) => {
      if (!isCurrentSession()) return;
      closeEditor();
      void client.invalidateQueries({ queryKey: ["system", "overview"] });
      const fresh = await settings.refetch();
      if (!isCurrentSession()) return;
      const matched =
        fresh.isSuccess &&
        fresh.data.revision === saved.revision &&
        fresh.data.rules.some((rule) => rule.key === body.key && rule.value === body.value);
      const { title, unit, applies } = labels[body.key];
      setResult(
        matched
          ? { text: `${title}已保存为 ${body.value} ${unit}，${applies}。`, warning: false }
          : {
              text: fresh.isSuccess
                ? "保存后设置又有更新，请核对当前值。"
                : "已保存，暂时无法核对最新值，请重试读取。",
              warning: true,
            },
      );
    },
    onError: async (error) => {
      if (!isCurrentSession()) return;
      if (error instanceof ProblemError && error.conflict) await settings.refetch();
    },
  });
  const data = settings.data;
  const pending = mutation.isPending;
  const blocked = !settings.isSuccess || settings.isPaused;
  const latest = data?.history[0];
  const ruleFor = (key: RuntimeSettingKey) => data?.rules.find((rule) => rule.key === key);
  const recent = latest && ruleFor(latest.key);
  const current = editor && ruleFor(editor.key);
  const outdated =
    editor &&
    (editor.revision !== data?.revision ||
      (mutation.error instanceof ProblemError && mutation.error.conflict));
  const valid =
    current &&
    /^\d+$/.test(editor.value) &&
    Number(editor.value) >= current.minimum &&
    Number(editor.value) <= current.maximum;
  function edit(rule: Rule, button: HTMLButtonElement, restore = false) {
    if (!data || pending) return;
    trigger.current = button;
    mutation.reset();
    setResult(undefined);
    setLocked(false);
    setEditor({
      key: rule.key,
      value: String(restore ? latest?.previous : rule.value),
      revision: data.revision,
      token: newIdempotencyKey(),
      restore,
    });
  }
  function form(rule: Rule) {
    if (!editor || editor.key !== rule.key) return null;
    const { title, unit, impact } = labels[rule.key];
    const disabled =
      blocked || pending || !valid || !!outdated || Number(editor.value) === rule.value;
    return (
      <form
        className="space-y-3 bg-surface-muted/50 p-4 text-sm"
        noValidate
        onKeyDown={(event) => {
          if (event.key === "Escape" && !event.nativeEvent.isComposing && !pending) {
            event.preventDefault();
            closeEditor();
          }
        }}
        onSubmit={(event) => {
          event.preventDefault();
          if (disabled) return;
          mutation.mutate({
            body: { base_revision: editor.revision, key: rule.key, value: Number(editor.value) },
            token: editor.token,
          });
        }}
      >
        {editor.restore ? (
          <p>
            将“{title}”恢复为 {editor.value} {unit}，并保留本次变更记录。
          </p>
        ) : (
          <>
            <label className="flex items-center gap-2">
              <Input
                autoFocus
                aria-label={title}
                aria-describedby="runtime-hint"
                aria-invalid={!valid}
                type="number"
                inputMode="numeric"
                min={rule.minimum}
                max={rule.maximum}
                step={1}
                className="max-w-36"
                disabled={pending}
                value={editor.value}
                onChange={(event) => {
                  mutation.reset();
                  setEditor({ ...editor, value: event.target.value, token: newIdempotencyKey() });
                }}
              />
              {unit}
            </label>
            <p
              id="runtime-hint"
              className={valid ? "text-xs text-secondary" : "text-xs text-danger"}
            >
              请输入 {rule.minimum} 至 {rule.maximum} 的整数，默认 {rule.default_value} {unit}。
            </p>
          </>
        )}
        <p className="text-[13px] leading-5 text-secondary">{impact}</p>
        {outdated ? (
          <p role="alert" className="text-warning">
            设置已在其他窗口更新。请核对新值后重新修改。
          </p>
        ) : (
          mutation.isError && (
            <p role="alert" className="text-danger">
              未能确认保存结果，输入已保留。请检查后重试。
            </p>
          )
        )}
        <div className="flex flex-wrap gap-2">
          <Button
            type="submit"
            ref={saveButton}
            loading={pending}
            loadingLabel="保存中"
            disabled={disabled}
          >
            {editor.restore ? "确认恢复" : "保存"}
          </Button>
          <Button
            type="button"
            autoFocus={editor.restore}
            variant="secondary"
            disabled={pending}
            onClick={closeEditor}
          >
            取消
          </Button>
        </div>
      </form>
    );
  }
  function setting(key: RuntimeSettingKey) {
    const rule = ruleFor(key);
    if (!rule) return null;
    const expanded = editor?.key === key && !editor.restore;
    const { title, unit } = labels[key];
    return (
      <div>
        <SettingRow
          title={title}
          value={`${rule.value} ${unit}`}
          action={
            <Button
              aria-label={(expanded ? "收起" : "修改") + title}
              aria-expanded={expanded}
              variant="ghost"
              size="compact"
              className="text-accent"
              disabled={pending || (!expanded && (blocked || !!editor))}
              onClick={(e) => (expanded ? closeEditor() : edit(rule, e.currentTarget))}
            >
              {expanded ? "收起" : "修改"}
            </Button>
          }
        />
        {expanded && form(rule)}
      </div>
    );
  }
  return (
    <div className="space-y-6">
      <SectionTitle title="运行设置">
        {!blocked && (
          <StateText>{data?.revision ? `已保存 · 第 ${data.revision} 版` : "使用默认值"}</StateText>
        )}
      </SectionTitle>
      {result && (
        <p
          role="status"
          className={result.warning ? "text-sm text-warning" : "text-sm text-success"}
        >
          {result.text}
        </p>
      )}
      {settings.isError || settings.isPaused ? (
        <ReadFailure
          name="运行设置"
          stale={!!data}
          retrying={settings.isFetching}
          retry={() => void settings.refetch()}
        />
      ) : settings.isPending ? (
        <PanelLoading label="读取运行设置" />
      ) : null}
      {data && (
        <>
          <SettingGroup title="直播与录制">
            {setting("poll_seconds")}
            <div>
              <SettingRow
                title="同时录制上限"
                description={active ? `正在录制 ${active} 场 · 暂时锁定` : "部署时配置，只读"}
                value={limits ? `${limits.recordings} 场` : "待核对"}
                action={
                  <Button
                    size="compact"
                    variant="ghost"
                    className="text-accent"
                    aria-expanded={locked}
                    onClick={() => setLocked(!locked)}
                  >
                    {locked ? "收起" : "查看原因"}
                  </Button>
                }
              />
              {locked && (
                <p className="bg-surface-muted/50 px-4 pb-4 pt-3 text-[13px] leading-6 text-secondary">
                  调整该上限需要更新录制服务，须等所有直播和录制结束后操作。此处不会重启服务或停止录制。
                </p>
              )}
            </div>
          </SettingGroup>
          <SettingGroup title="语音转写">{setting("asr_per_session")}</SettingGroup>
          <SettingGroup title="AI 分析">{setting("ai_retries")}</SettingGroup>
          {overview.isError && (
            <ReadFailure name="录制上限与运行规则" retry={() => void overview.refetch()} />
          )}
          <div>
            <Disclosure title="更多运行规则">
              <div className="space-y-2 text-[13px] leading-6 text-secondary">
                <p>开播检测只调整已离线房间的间隔。录制中不会自动重启。</p>
                <p>转写并发按单场直播计算。分析任务保留创建时的设置，费用待核实的请求不重发。</p>
                {limits && (
                  <p>
                    每场最多并行 {limits.timeline_per_session} 个时间轴任务。任务每{" "}
                    {limits.heartbeat_seconds} 秒报到一次，租约 {limits.lease_timeout_seconds}{" "}
                    秒到期。
                  </p>
                )}
              </div>
            </Disclosure>
            <Disclosure
              title="变更记录与恢复"
              aside={latest ? formatBeijingTime(latest.changed_at) : "暂无记录"}
              onToggle={(open) => {
                if (!open && editor?.restore && !pending) setEditor(undefined);
              }}
            >
              {!latest ? (
                <p className="text-sm text-secondary">修改后可在这里恢复上一次的值。</p>
              ) : (
                <div className="divide-y divide-border">
                  {data.history.map((change) => (
                    <div key={change.revision}>
                      <SettingRow
                        title={labels[change.key].title}
                        description={formatBeijingTime(change.changed_at, "exact")}
                        value={`${change.previous} → ${change.value} ${labels[change.key].unit}`}
                        action={
                          change === latest &&
                          recent &&
                          change.previous >= recent.minimum &&
                          change.previous <= recent.maximum && (
                            <Button
                              variant="ghost"
                              size="compact"
                              className="text-accent"
                              disabled={!!editor || pending || blocked}
                              onClick={(e) => edit(recent, e.currentTarget, true)}
                            >
                              恢复原值
                            </Button>
                          )
                        }
                      />
                      {change === latest && recent && editor?.restore && form(recent)}
                    </div>
                  ))}
                </div>
              )}
            </Disclosure>
          </div>
        </>
      )}
    </div>
  );
}
