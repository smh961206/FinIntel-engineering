import { Link, useParams } from "react-router-dom";
import { ArrowLeft, ChevronDown } from "lucide-react";
import type { PromptVersion } from "../api/prompts";
import { Button } from "../components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "../components/ui/popover";
import { SegmentedControl } from "../components/ui/segmented-control";
import { CopyValue } from "../components/CopyValue";
import {
  usageChoices,
  usageParams,
  type PromptUsage,
  type PromptView,
  type UsageScope,
} from "./promptUsage";

export function UsageMenu({
  version,
  view,
  disabled,
}: {
  version: PromptVersion;
  view: PromptView;
  disabled: boolean;
}) {
  const { templateId } = useParams();
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="compact"
          className="text-accent"
          disabled={disabled}
          title={disabled ? "请先保存或放弃修改" : "在任务中心查看当前版本"}
        >
          使用记录 <ChevronDown aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent aria-label="查看使用记录" className="w-60 p-2" align="start">
        <p className="px-2 py-1 text-xs text-secondary">在任务中心查看 V{version.revision}</p>
        {usageChoices.map(([kind, label]) => (
          <Link
            key={kind}
            className="block rounded-control p-2 text-sm hover:bg-surface-muted focus-visible:bg-surface-muted"
            to={
              "/tasks?" +
              new URLSearchParams({
                from: templateId ? "prompt-template" : "prompt-directory",
                ...usageParams(version.template_id, version.id, view),
                prompt_usage: kind,
              }).toString()
            }
          >
            {label}
            <span className="block text-xs text-secondary">
              {kind === "production" ? "已关联此版本的业务运行" : "含基线、候选和离线回放"}
            </span>
          </Link>
        ))}
      </PopoverContent>
    </Popover>
  );
}

export function UsageBar({
  source,
  title,
  change,
  remove,
}: {
  source: UsageScope;
  title: string;
  change: (value: PromptUsage) => void;
  remove: () => void;
}) {
  return (
    <section aria-label="提示词使用记录" className="mb-3 flex flex-wrap items-center gap-2 text-xs">
      <Link
        className="inline-flex items-center gap-1 rounded-control px-2 py-1.5 font-medium text-accent hover:bg-accent-soft pointer-coarse:min-h-11"
        to={source.path}
      >
        <ArrowLeft className="size-3.5" aria-hidden />
        返回提示词工程
      </Link>
      <span className="inline-flex items-center gap-1">
        <span className="font-medium text-ink">{title}</span>
        <span className="font-mono text-secondary" title={source.version}>
          #{source.version.slice(-8)}
        </span>
        <CopyValue compact label="提示词版本编号" value={source.version} />
      </span>
      <SegmentedControl
        label="提示词用途"
        options={usageChoices}
        value={source.usage}
        onChange={change}
      />
      <Button size="compact" variant="ghost" onClick={remove}>
        移除版本范围
      </Button>
      <p className="basis-full text-secondary">
        {source.usage === "production"
          ? "仅含已登记的非模拟业务运行，按任务计数。"
          : "含基线或候选使用此版本的评测，包括排队和离线回放。叠加模型或费用时只匹配对应运行。"}
      </p>
    </section>
  );
}
