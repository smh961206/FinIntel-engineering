import { Textarea } from "../components/ui/textarea";
import { useMutation } from "@tanstack/react-query";
import { Bot, FlaskConical, ListChecks, Play } from "lucide-react";
import { useState } from "react";

import { isProblemError } from "../api/client";
import {
  createFakeAITask,
  createFakeTask,
  type FakeAITaskWrite,
  type FakeTaskWrite,
} from "../api/tasks";
import { Button } from "../components/ui/button";
import { PanelHeading } from "../components/PanelHeader";
import { useSheetReturnFocus } from "../lib/useSheetReturnFocus";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogTitle,
} from "../components/ui/dialog";
import { Input } from "../components/ui/input";
import { Select } from "../components/ui/select";
import { cn } from "../lib/utils";

type TaskKind = "runtime" | "ai";
type RuntimeMode = NonNullable<FakeTaskWrite["mode"]>;
type AIScenario = FakeAITaskWrite["scenario"];

type CreateInput = { kind: "runtime"; body: FakeTaskWrite } | { kind: "ai"; body: FakeAITaskWrite };

const normalRuntimeMode = {
  value: "success",
  label: "正常完成",
  description: "按步更新进度，最终标记为成功。",
} as const satisfies { value: RuntimeMode; label: string; description: string };

const runtimeModes: ReadonlyArray<{
  value: RuntimeMode;
  label: string;
  description: string;
}> = [
  normalRuntimeMode,
  {
    value: "partial_success",
    label: "输入缺失",
    description: "模拟输入缺失，保留诊断记录。",
  },
  {
    value: "transient_failure",
    label: "临时失败",
    description: "模拟可重试错误，用于验证自动重试流程。",
  },
  {
    value: "terminal_failure",
    label: "最终失败",
    description: "模拟不可重试错误，并记录失败结果。",
  },
];

const successfulAIScenario = {
  value: "success",
  label: "成功并结算费用",
  description: "完成一次 Fake 回答并记录正常费用。",
} as const satisfies { value: AIScenario; label: string; description: string };

const aiScenarios: ReadonlyArray<{
  value: AIScenario;
  label: string;
  description: string;
}> = [
  successfulAIScenario,
  {
    value: "budget_exhausted",
    label: "预算耗尽",
    description: "进入预算等待场景，用于验证等待与恢复流程。",
  },
  {
    value: "unknown_cost",
    label: "未知费用",
    description: "用于验证不确定费用被保留并等待对账。",
  },
];

function problemText(error: unknown): string {
  return isProblemError(error)
    ? `${error.problem.title}（${error.problem.code}）${error.problem.detail ?? ""}`
    : "请求失败，请检查本地 API 与网络连接。";
}

function validInteger(value: string, min: number, max: number) {
  if (!/^\d+$/.test(value)) return null;
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) && parsed >= min && parsed <= max ? parsed : null;
}

export function TaskCreateSheet({
  open,
  onOpenChange,
  csrfToken,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  csrfToken: string;
  onCreated: (taskId: string) => void;
}) {
  const returnFocus = useSheetReturnFocus();
  const [kind, setKind] = useState<TaskKind>("runtime");
  const [workMs, setWorkMs] = useState("2500");
  const [steps, setSteps] = useState("12");
  const [mode, setMode] = useState<RuntimeMode>("success");
  const [question, setQuestion] = useState("总结 Fake 知识库中的示例观点。");
  const [scenario, setScenario] = useState<AIScenario>("success");
  const [validation, setValidation] = useState<string | null>(null);
  const create = useMutation({
    mutationFn: (input: CreateInput) =>
      input.kind === "runtime"
        ? createFakeTask(csrfToken, input.body)
        : createFakeAITask(csrfToken, input.body),
    onSuccess: (accepted) => onCreated(accepted.task_id),
  });

  const selectKind = (next: TaskKind) => {
    setKind(next);
    setValidation(null);
    create.reset();
  };

  const runtimeMode = runtimeModes.find((item) => item.value === mode) ?? normalRuntimeMode;
  const aiScenario = aiScenarios.find((item) => item.value === scenario) ?? successfulAIScenario;

  const submit = () => {
    setValidation(null);
    if (kind === "runtime") {
      const parsedWorkMs = validInteger(workMs, 0, 600_000);
      const parsedSteps = validInteger(steps, 1, 1000);
      if (parsedWorkMs === null) {
        setValidation("预计耗时必须是 0 到 600000 之间的整数毫秒数。");
        return;
      }
      if (parsedSteps === null) {
        setValidation("进度步数必须是 1 到 1000 之间的整数。");
        return;
      }
      create.mutate({
        kind: "runtime",
        body: { work_ms: parsedWorkMs, steps: parsedSteps, mode },
      });
      return;
    }
    const trimmedQuestion = question.trim();
    if (!trimmedQuestion) {
      setValidation("请输入 AI 模拟问题。");
      return;
    }
    create.mutate({ kind: "ai", body: { question: trimmedQuestion, scenario } });
  };

  const error = validation ?? (create.isError ? problemText(create.error) : null);

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (create.isPending) return;
        if (!next) {
          setValidation(null);
          create.reset();
        }
        onOpenChange(next);
      }}
    >
      <DialogContent motion="right-sheet" className="p-0" {...returnFocus}>
        <div className="flex min-h-0 flex-1 flex-col">
          <DialogHeader className="py-5 pr-14">
            <DialogTitle icon={FlaskConical}>新建模拟任务</DialogTitle>
            <DialogDescription>选择一种 Fake 任务，并设置仅用于本次运行的参数。</DialogDescription>
          </DialogHeader>
          <form
            className="flex min-h-0 flex-1 flex-col"
            noValidate
            onSubmit={(event) => {
              event.preventDefault();
              submit();
            }}
          >
            <DialogBody className="space-y-6 py-5">
              <p className="flex items-start gap-2 rounded-[6px] border border-border bg-surface-muted/60 px-3 py-2.5 text-xs leading-5 text-secondary">
                <FlaskConical aria-hidden className="mt-0.5 size-4 shrink-0 text-accent" />
                此入口只在 Fake 环境出现，不会访问真实平台或付费模型。
              </p>

              <fieldset>
                <legend>
                  <PanelHeading as="span" icon={ListChecks} className="text-sm">
                    任务类型
                  </PanelHeading>
                </legend>
                <div className="mt-3 grid gap-2 sm:grid-cols-2">
                  {(
                    [
                      {
                        value: "runtime",
                        label: "运行时模拟任务",
                        description: "验证进度、暂停、重试和失败。",
                        icon: ListChecks,
                      },
                      {
                        value: "ai",
                        label: "AI 模拟任务",
                        description: "验证预算、费用与 Agent 执行。",
                        icon: Bot,
                      },
                    ] as const
                  ).map((item) => {
                    const Icon = item.icon;
                    const checked = kind === item.value;
                    return (
                      <label key={item.value} className="cursor-pointer">
                        <input
                          type="radio"
                          name="simulation-kind"
                          value={item.value}
                          checked={checked}
                          className="peer sr-only"
                          onChange={() => selectKind(item.value)}
                        />
                        <span
                          className={cn(
                            "flex h-full items-start gap-3 rounded-[8px] border p-3 transition-colors peer-focus-visible:ring-2 peer-focus-visible:ring-accent/35",
                            checked
                              ? "border-accent/55 bg-accent-soft"
                              : "border-border bg-surface hover:bg-surface-muted/60",
                          )}
                        >
                          <span
                            className={cn(
                              "grid size-8 shrink-0 place-items-center rounded-full",
                              checked
                                ? "bg-accent text-accent-foreground"
                                : "bg-surface-muted text-secondary",
                            )}
                          >
                            <Icon aria-hidden className="size-4" />
                          </span>
                          <span className="min-w-0">
                            <span className="block text-sm font-medium text-ink">{item.label}</span>
                            <span className="mt-1 block text-xs leading-5 text-secondary">
                              {item.description}
                            </span>
                          </span>
                        </span>
                      </label>
                    );
                  })}
                </div>
              </fieldset>

              {kind === "runtime" ? (
                <div className="space-y-4">
                  <div className="grid gap-2">
                    <label className="text-sm font-medium" htmlFor="simulation-runtime-mode">
                      运行结果
                    </label>
                    <span className="[&>span]:w-full">
                      <Select
                        id="simulation-runtime-mode"
                        className="w-full min-w-0"
                        value={mode}
                        onChange={(event) => setMode(event.target.value as RuntimeMode)}
                        aria-describedby="simulation-runtime-mode-help"
                      >
                        {runtimeModes.map((item) => (
                          <option key={item.value} value={item.value}>
                            {item.label}
                          </option>
                        ))}
                      </Select>
                    </span>
                    <span
                      id="simulation-runtime-mode-help"
                      className="text-xs leading-5 text-secondary"
                    >
                      {runtimeMode.description}
                    </span>
                  </div>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <div className="grid content-start gap-2">
                      <label className="text-sm font-medium" htmlFor="simulation-work-ms">
                        预计耗时（毫秒）
                      </label>
                      <Input
                        id="simulation-work-ms"
                        type="number"
                        inputMode="numeric"
                        min={0}
                        max={600_000}
                        step={100}
                        value={workMs}
                        onChange={(event) => setWorkMs(event.target.value)}
                        aria-describedby="simulation-work-ms-help"
                      />
                      <span
                        id="simulation-work-ms-help"
                        className="text-xs leading-5 text-secondary"
                      >
                        0 为立即完成，最大 600000 毫秒。
                      </span>
                    </div>
                    <div className="grid content-start gap-2">
                      <label className="text-sm font-medium" htmlFor="simulation-steps">
                        进度步数
                      </label>
                      <Input
                        id="simulation-steps"
                        type="number"
                        inputMode="numeric"
                        min={1}
                        max={1000}
                        step={1}
                        value={steps}
                        onChange={(event) => setSteps(event.target.value)}
                        aria-describedby="simulation-steps-help"
                      />
                      <span id="simulation-steps-help" className="text-xs leading-5 text-secondary">
                        进度会按此数量分段更新，可取 1 到 1000。
                      </span>
                    </div>
                  </div>
                </div>
              ) : (
                <div className="space-y-4">
                  <div className="grid gap-2">
                    <label className="text-sm font-medium" htmlFor="simulation-ai-scenario">
                      费用场景
                    </label>
                    <span className="[&>span]:w-full">
                      <Select
                        id="simulation-ai-scenario"
                        className="w-full min-w-0"
                        value={scenario}
                        onChange={(event) => setScenario(event.target.value as AIScenario)}
                        aria-describedby="simulation-ai-scenario-help"
                      >
                        {aiScenarios.map((item) => (
                          <option key={item.value} value={item.value}>
                            {item.label}
                          </option>
                        ))}
                      </Select>
                    </span>
                    <span
                      id="simulation-ai-scenario-help"
                      className="text-xs leading-5 text-secondary"
                    >
                      {aiScenario.description}
                    </span>
                  </div>
                  <div className="grid gap-2">
                    <div className="flex items-center justify-between gap-3 text-sm font-medium">
                      <label htmlFor="simulation-ai-question">问题内容</label>
                      <span className="text-xs font-normal tabular-nums text-muted">
                        {question.length}/500
                      </span>
                    </div>
                    <Textarea
                      id="simulation-ai-question"
                      required
                      rows={5}
                      maxLength={500}
                      value={question}
                      onChange={(event) => setQuestion(event.target.value)}
                      aria-describedby="simulation-ai-question-help"
                      className="min-h-28 w-full resize-y rounded-[6px] border border-border bg-surface px-3 py-2 text-sm leading-6 text-ink transition-[border-color,background-color,box-shadow] duration-150 ease-out placeholder:text-muted focus:border-accent/60 focus:ring-2 focus:ring-accent/15 focus:outline-none"
                    />
                    <span
                      id="simulation-ai-question-help"
                      className="text-xs leading-5 text-secondary"
                    >
                      用于构造本次 Fake AI 请求，最多输入 500 个字符。
                    </span>
                  </div>
                </div>
              )}
              {error && (
                <p
                  role="alert"
                  className="break-words rounded-[6px] border border-danger/30 bg-danger/5 px-3 py-2 text-xs leading-5 text-danger"
                >
                  无法创建任务：{error}
                </p>
              )}
            </DialogBody>

            <DialogFooter className="block py-4">
              <div className="flex items-center justify-end gap-2">
                <DialogClose asChild>
                  <Button type="button" disabled={create.isPending}>
                    取消
                  </Button>
                </DialogClose>
                <Button
                  type="submit"
                  variant="primary"
                  loading={create.isPending}
                  loadingLabel="正在创建"
                >
                  <Play aria-hidden />
                  开始运行
                </Button>
              </div>
            </DialogFooter>
          </form>
        </div>
      </DialogContent>
    </Dialog>
  );
}
