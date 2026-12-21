import { useMutation } from "@tanstack/react-query";
import { Braces, MessageSquareText, TestTube } from "lucide-react";
import { PanelHeading } from "../components/PanelHeader";
import { useMemo } from "react";
import { previewPrompt, type PromptVersion } from "../api/prompts";
import { CopyValue } from "../components/CopyValue";
import { StatusBadge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { useSession } from "../session/SessionProvider";

function inspectSample(text: string, keys: string[]) {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return { error: "JSON 格式有误，请检查引号、逗号和括号。" };
  }
  if (!value || typeof value !== "object" || Array.isArray(value))
    return { error: "样本必须是 JSON 对象。" };
  const missing = keys.filter((key) => !Object.hasOwn(value, key));
  if (missing.length) return { error: "缺少必填变量：" + missing.join("、"), missing };
  return { payload: value as Record<string, unknown> };
}

export function PromptPreviewPanel({
  version,
  working,
  input,
  setSample,
}: {
  version: PromptVersion;
  working: boolean;
  input: string | null;
  setSample: (text: string) => void;
}) {
  const { csrfToken } = useSession();
  const sample =
    input ??
    JSON.stringify(
      Object.fromEntries(version.required_payload_keys.map((key) => [key, null])),
      null,
      2,
    );
  const checked = useMemo(
    () => inspectSample(sample, version.required_payload_keys),
    [sample, version.required_payload_keys],
  );
  const preview = useMutation({
    mutationFn: (payload: Record<string, unknown>) =>
      previewPrompt(version.template_id, { version_id: version.id, payload }, csrfToken),
  });

  function update(text: string) {
    setSample(text);
    preview.reset();
  }

  function fillMissing(keys: string[]) {
    // 仅插入缺少的键，避免对已有数字或字符串重新序列化。
    const body = sample.trim().slice(1, -1).trimEnd();
    const extra = keys.map((key) => "  " + JSON.stringify(key) + ": null").join(",\n");
    update("{" + (body ? body + "," : "") + "\n" + extra + "\n}");
  }

  return (
    <div className="space-y-3 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <PanelHeading as="h3" icon={Braces} className="text-sm">
          样本 JSON
        </PanelHeading>
        <span className="text-xs text-secondary">本地编译 · 不调用模型</span>
      </div>
      <textarea
        aria-label="样本 JSON"
        aria-invalid={!!checked.error}
        spellCheck={false}
        rows={8}
        className="block w-full resize-y rounded-md border border-border bg-surface px-3 py-2 font-mono text-sm leading-6 text-ink outline-none focus-visible:ring-2 focus-visible:ring-accent/50 aria-invalid:border-danger"
        value={sample}
        onChange={(event) => update(event.target.value)}
      />
      {checked.error && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-danger">
          <span role="alert">{checked.error}</span>
          {checked.missing && (
            <Button size="compact" onClick={() => fillMissing(checked.missing)}>
              补齐缺失字段
            </Button>
          )}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="primary"
          disabled={working || !checked.payload}
          loading={preview.isPending}
          onClick={() => checked.payload && preview.mutate(checked.payload)}
        >
          <TestTube /> 编译检查
        </Button>
        {working ? (
          <p className="text-xs text-warning">请先保存修改，再预览草稿版本。</p>
        ) : (
          preview.isSuccess && (
            <StatusBadge tone="success">V{version.revision} 编译成功</StatusBadge>
          )
        )}
      </div>
      {!working && preview.isError && (
        <p role="alert" className="text-sm text-danger">
          {preview.error.message}
        </p>
      )}
      {!working &&
        preview.data &&
        (
          [
            ["系统消息", preview.data.system_message, MessageSquareText],
            ["样本数据消息", preview.data.data_message, Braces],
          ] as const
        ).map(([label, content, icon]) => (
          <div key={label}>
            <div className="flex items-center justify-between text-sm font-medium">
              <PanelHeading as="h3" icon={icon}>
                {label}
              </PanelHeading>
              <CopyValue compact label={label} value={content} />
            </div>
            <pre className="max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border bg-surface-muted p-3 text-xs leading-5">
              {content}
            </pre>
          </div>
        ))}
    </div>
  );
}
