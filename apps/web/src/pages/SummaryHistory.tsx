import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { BookOpenText, History } from "lucide-react";
import type { ApiSchemas } from "../api/client";
import { listPromptSamples, listSummaryHistory } from "../api/prompts";
import { ReadFailure } from "../components/ReadFailure";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "../components/ui/dialog";
import { Select } from "../components/ui/select";
import { SegmentedControl } from "../components/ui/segmented-control";
import { stageOptions } from "./summaryStages";

type Snapshot = ApiSchemas["PromptSummarySnapshot"];

function SummaryHistoryView({ id }: { id: string }) {
  const [content, setContent] = useState("");
  const samples = useQuery({
    queryKey: ["prompt-samples", id, "PT-010"],
    queryFn: ({ signal }) => listPromptSamples(id, "PT-010", signal),
  });
  const sessions = new Map(
    (samples.data?.items ?? []).map((row) => [row.content_id, row.content_title]),
  );
  const history = useQuery({
    queryKey: ["summary-history", id, content],
    queryFn: ({ signal }) => listSummaryHistory(id, content, signal),
    enabled: !!content,
  });
  return (
    <div className="space-y-3 text-sm">
      {samples.isError ? (
        <ReadFailure name="历史样本" retry={() => void samples.refetch()} />
      ) : (
        <Select
          className="w-full"
          aria-label="历史直播"
          value={content}
          onChange={(e) => setContent(e.target.value)}
        >
          <option value="">
            {samples.isPending ? "正在读取样本…" : sessions.size ? "选择直播场次" : "暂无历史场次"}
          </option>
          {[...sessions].map(([key, title]) => (
            <option key={key} value={key}>
              {title || "直播"} · {key.slice(0, 8)}
            </option>
          ))}
        </Select>
      )}
      {content &&
        (history.isError ? (
          <ReadFailure name="历史总结" retry={() => void history.refetch()} />
        ) : history.isPending ? (
          <p>正在读取历史总结…</p>
        ) : (
          <CompareHistory key={content} items={history.data.items} />
        ))}
    </div>
  );
}

export function SummaryHistoryDialog({ id }: { id: string }) {
  const [open, setOpen] = useState(false);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button
          size="compact"
          variant="ghost"
          className="px-2"
          aria-label="历史总结对照"
          title="历史总结对照"
        >
          <BookOpenText />
          <span className="hidden @sm:inline">历史总结</span>
        </Button>
      </DialogTrigger>
      <DialogContent variant="detail">
        <DialogHeader>
          <DialogTitle icon={History}>历史总结对照</DialogTitle>
          <DialogDescription>
            对照同一份逐字稿已生成的总结。只读历史结果，不调用模型，不作为发布凭据。
          </DialogDescription>
        </DialogHeader>
        <DialogBody>{open && <SummaryHistoryView id={id} />}</DialogBody>
      </DialogContent>
    </Dialog>
  );
}

export function CompareHistory({ items }: { items: Snapshot[] }) {
  const [primary, setPrimary] = useState("");
  const [secondary, setSecondary] = useState("");
  const [phase, setPhase] = useState("详述");
  const left = items.find((r) => r.version_id === primary) ?? items[0];
  if (!left) return <p>本场暂无可回放的分阶段总结。</p>;
  const options = items.filter(
    (r) => r.sample_hash === left.sample_hash && r.prompt_revision !== left.prompt_revision,
  );
  const right = options.find((r) => r.version_id === secondary) ?? options[0];
  return (
    <>
      <SegmentedControl label="回放内容" value={phase} onChange={setPhase} options={stageOptions} />
      {right && (left.model !== right.model || left.compact !== right.compact) && (
        <p className="text-xs text-warning">模型或详述精简方式不同，差异不能完全归因于提示词。</p>
      )}
      <div className="grid gap-3 @xl:grid-cols-2">
        {[left, right].map((item, i) => {
          if (!item) return <p key="empty">同一份逐字稿还没有其他提示词版本的总结。</p>;
          const sections = item.sections.filter((s) => phase === "全文" || s.phase === phase);
          const intro = phase === "全文" || phase === "综述";
          const chars = sections.reduce(
            (n, s) => n + Array.from(s.text).length,
            intro ? Array.from(item.brief).length : 0,
          );
          return (
            <article
              key={i}
              className="min-w-0 space-y-2 rounded-md border border-border p-3 wrap-anywhere"
            >
              <Select
                className="w-full"
                aria-label={i ? "对照版本" : "主版本"}
                value={item.version_id}
                onChange={(e) => (i ? setSecondary(e.target.value) : setPrimary(e.target.value))}
              >
                {(i ? options : items).map((row) => (
                  <option key={row.version_id} value={row.version_id}>
                    提示词 V{row.prompt_revision} · 总结第 {row.revision} 版
                  </option>
                ))}
              </Select>
              <p className="text-xs text-secondary">
                {item.model} · {item.compact ? "精简详述" : "常规详述"}
              </p>
              <p className="text-xs text-secondary">
                {sections.length} 节 · {chars} 字符 · 与时间轴整段相同{" "}
                {sections.filter((s) => s.timeline_copy).length} 节
              </p>
              {intro && (
                <>
                  <h4 className="font-semibold">{item.title}</h4>
                  <p>{item.brief}</p>
                </>
              )}
              {sections.map((section, j) => (
                <div key={j}>
                  <h4 className="font-medium">
                    {section.heading.replaceAll("｜", " · ")}{" "}
                    <span className="text-xs text-secondary">依据 {section.references} 处</span>
                  </h4>
                  <p className="whitespace-pre-wrap leading-6 text-secondary">{section.text}</p>
                </div>
              ))}
              {!sections.length && <p>本阶段无内容。</p>}
            </article>
          );
        })}
      </div>
    </>
  );
}
