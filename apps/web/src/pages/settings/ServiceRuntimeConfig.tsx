import { PanelHeading } from "../../components/PanelHeader";
import { Settings2 } from "lucide-react";
import { Pagination } from "../../components/Pagination";
import { usePagination } from "../../lib/usePagination";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  loadRuntimeConfig,
  publishRuntimeConfig,
  type RuntimeServiceKey,
  type RuntimeServiceState,
  type RuntimeServiceValues,
} from "../../api/externalServices";
import { ReadFailure } from "../../components/ReadFailure";
import { Badge, StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Select } from "../../components/ui/select";
import { InlineLoading } from "../../components/ui/skeleton";
import { formatBeijingTime, newIdempotencyKey } from "../../lib/utils";
import { useSession } from "../../session/SessionProvider";

const configQuery = ["external-services", "runtime-config"] as const;
const priceValid = (value: string) => /^\d{1,16}(\.\d{1,8})?$/.test(value) && Number(value) > 0;

function RuntimeForm({ state }: { state: RuntimeServiceState | undefined }) {
  const key = state?.key ?? "deepseek.pro";
  const revision = state?.published.revision ?? 0;
  const versions = state?.versions ?? [];
  const initial: RuntimeServiceValues = state?.published.values ?? {
    endpoint: "https://api.deepseek.com/chat/completions",
    model_id: "deepseek-v4-pro",
    price_version: "",
    input_per_million: null,
    output_per_million: null,
    rate_per_hour: null,
    preprocessing: null,
  };
  const client = useQueryClient();
  const { csrfToken } = useSession();
  const [base, setBase] = useState(revision);
  const [values, setValues] = useState(initial);
  const [confirm, setConfirm] = useState(false);
  const [history, setHistory] = useState("");
  const historyPage = usePagination(versions, "services.runtime.history.page", key, 10);
  const selectedHistory = versions.find((item) => String(item.revision) === history);
  const [notice, setNotice] = useState("");
  const mutation = useMutation({
    mutationFn: (idempotencyKey: string) =>
      publishRuntimeConfig(key, { base_revision: base, values }, csrfToken, idempotencyKey),
    onSuccess: async (version) => {
      setBase(version.revision);
      setValues(version.values);
      setConfirm(false);
      setHistory("");
      setNotice(`V${version.revision} 已发布，等待后台切换到新配置。`);
      await client.invalidateQueries({ queryKey: ["external-services"] });
    },
  });
  const asr = key === "deepseek.asr";
  const valid =
    /^[^:\s]{1,128}$/.test(values.price_version) &&
    (asr
      ? priceValid(values.rate_per_hour ?? "")
      : priceValid(values.input_per_million ?? "") && priceValid(values.output_per_million ?? ""));
  const dirty = JSON.stringify(values) !== JSON.stringify(initial);
  const stale = base !== revision;
  const change = () => {
    setConfirm(false);
    setNotice("");
    mutation.reset();
  };
  return (
    <div className="rounded-lg border border-border p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <PanelHeading as="h3" icon={Settings2} className="text-sm">
          运行配置
        </PanelHeading>
        <div className="flex flex-wrap items-center gap-2">
          <Badge>{revision ? "已发布 V" + String(revision) : "尚未定价"}</Badge>
          <StatusBadge tone={state?.loaded_revision === revision ? "success" : "warning"}>
            {state?.loaded_revision === revision
              ? `后台已使用 V${state.loaded_revision}`
              : state?.loaded_revision
                ? `仍在使用 V${state.loaded_revision} · 新版本待生效`
                : revision
                  ? "等待后台切换"
                  : "未发布"}
          </StatusBadge>
        </div>
      </div>
      <p className="mt-2 text-xs text-secondary">
        单价用于预估费用和检查预算。供应商调价时再修改，发布后等后台切换版本才生效。
      </p>
      <div className="mt-4 grid gap-4 sm:grid-cols-2 [&_select]:min-w-0 [&_select]:w-full">
        <label className="grid min-w-0 gap-1.5 text-sm font-medium">
          <span>模型</span>
          <Input
            aria-label="运行模型"
            value={values.model_id}
            className="bg-surface-muted text-secondary"
            readOnly
          />
        </label>
        <label className="grid min-w-0 gap-1.5 text-sm font-medium">
          <span>价格版本</span>
          <Input
            aria-label="价格版本"
            value={values.price_version}
            maxLength={128}
            onChange={(e) => {
              change();
              setValues({ ...values, price_version: e.target.value });
            }}
          />
        </label>
        {asr ? (
          <>
            <label className="grid min-w-0 gap-1.5 text-sm font-medium">
              <span>每小时价格（元）</span>
              <Input
                aria-label="每小时价格（元）"
                inputMode="decimal"
                value={values.rate_per_hour ?? ""}
                onChange={(e) => {
                  change();
                  setValues({ ...values, rate_per_hour: e.target.value });
                }}
              />
            </label>
            <label className="grid min-w-0 gap-1.5 text-sm font-medium">
              <span>音频预处理</span>
              <Select
                aria-label="音频预处理"
                value={values.preprocessing ?? "pcm16-v1"}
                onChange={(e) => {
                  change();
                  setValues({
                    ...values,
                    preprocessing: e.target.value === "gain-v1" ? "gain-v1" : "pcm16-v1",
                  });
                }}
              >
                <option value="pcm16-v1">保留原音量</option>
                <option value="gain-v1">增强偏小的声音</option>
              </Select>
            </label>
          </>
        ) : (
          <>
            <label className="grid min-w-0 gap-1.5 text-sm font-medium">
              <span>百万输入 Token 价格（元）</span>
              <Input
                aria-label="百万输入 Token 价格（元）"
                inputMode="decimal"
                value={values.input_per_million ?? ""}
                onChange={(e) => {
                  change();
                  setValues({ ...values, input_per_million: e.target.value });
                }}
              />
            </label>
            <label className="grid min-w-0 gap-1.5 text-sm font-medium">
              <span>百万输出 Token 价格（元）</span>
              <Input
                aria-label="百万输出 Token 价格（元）"
                inputMode="decimal"
                value={values.output_per_million ?? ""}
                onChange={(e) => {
                  change();
                  setValues({ ...values, output_per_million: e.target.value });
                }}
              />
            </label>
          </>
        )}
        <p className="text-xs text-secondary sm:col-span-2">
          价格版本用来区分调价记录，可填价目生效日期，例如 2026-12-21。
          {asr
            ? "录音声音偏小时可尝试音量增强，原录音保持不变。"
            : "输入指发给模型的内容，输出指模型生成的回答。Token 是模型计算文本用量的单位。"}
        </p>
      </div>
      {dirty && !valid && (
        <p role="alert" className="mt-3 text-sm text-danger">
          请填写价格版本和大于 0 的单价。版本不能包含空格或冒号，单价最多 8 位小数。
        </p>
      )}
      <div className="mt-4 flex flex-wrap items-end justify-between gap-3 border-t border-border pt-4">
        {versions.length > 0 && (
          <div className="grid min-w-0 max-w-full gap-1.5 text-sm font-medium [&_select]:w-full [&_select]:min-w-0 [&_select]:truncate">
            <label htmlFor="runtime-history">历史运行配置</label>
            <Select
              id="runtime-history"
              aria-label="历史运行配置"
              value={history}
              onChange={(e) => {
                const selected = e.target.value;
                setHistory(selected);
                const version = versions.find((item) => String(item.revision) === selected);
                if (version) {
                  change();
                  setBase(revision);
                  setValues(version.values);
                }
              }}
            >
              <option value="">载入历史参数</option>
              {selectedHistory &&
                !historyPage.items.some((item) => item.revision === selectedHistory.revision) && (
                  <option value={selectedHistory.revision}>
                    V{selectedHistory.revision} · {formatBeijingTime(selectedHistory.published_at)}
                  </option>
                )}
              {historyPage.items.map((version) => (
                <option key={version.revision} value={version.revision}>
                  V{version.revision} · {formatBeijingTime(version.published_at)}
                </option>
              ))}
            </Select>
            <Pagination {...historyPage.controls} />
          </div>
        )}
        <div className="ml-auto flex flex-wrap justify-end gap-2">
          {dirty && (
            <Button
              disabled={mutation.isPending}
              onClick={() => {
                change();
                setValues(initial);
                setBase(revision);
                setHistory("");
              }}
            >
              重置参数
            </Button>
          )}
          <Button
            variant="primary"
            disabled={!valid || !dirty || stale || mutation.isPending || confirm}
            onClick={() => setConfirm(true)}
          >
            发布运行配置
          </Button>
        </div>
      </div>
      {stale && (
        <p role="alert" className="mt-3 text-sm text-warning">
          已有新版本，请关闭明细后重新打开。
        </p>
      )}
      {confirm && (
        <div className="mt-3 rounded-md border border-border bg-surface-muted p-3">
          <p className="text-sm">
            确认发布新的运行配置？现有授权与预算限制仍然生效，加载前保留当前运行版本。
          </p>
          <div className="mt-3 flex flex-wrap justify-end gap-2">
            <Button disabled={mutation.isPending} onClick={() => setConfirm(false)}>
              继续编辑
            </Button>
            <Button
              variant="primary"
              loading={mutation.isPending}
              disabled={stale || !valid}
              onClick={() => mutation.mutate(newIdempotencyKey())}
            >
              确认发布运行配置
            </Button>
          </div>
        </div>
      )}
      {notice && (
        <p role="status" className="mt-3 text-sm text-success">
          {notice}
        </p>
      )}
      {mutation.error && (
        <p role="alert" className="mt-3 text-sm text-danger">
          {mutation.error.message}
        </p>
      )}
    </div>
  );
}

export function ServiceRuntimeConfig({ serviceKey }: { serviceKey: RuntimeServiceKey }) {
  const query = useQuery({
    queryKey: configQuery,
    queryFn: ({ signal }) => loadRuntimeConfig(signal),
  });
  if (query.isPending) return <InlineLoading label="正在读取运行配置" />;
  if (query.isError)
    return (
      <ReadFailure
        name="运行配置"
        retry={() => {
          void query.refetch();
        }}
      />
    );
  const state = query.data.find((item) => item.key === serviceKey);
  if (!state && serviceKey !== "deepseek.pro")
    return (
      <p className="rounded-lg border border-border p-3 text-sm text-secondary">
        待迁移现有运行配置。
      </p>
    );
  return <RuntimeForm state={state} />;
}
