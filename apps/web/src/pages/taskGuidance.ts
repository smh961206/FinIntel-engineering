import type { Task } from "../api/tasks";

const uncertainCalls = new Set([
  "unknown_external_side_effect",
  "UNKNOWN_EXTERNAL_RESULT",
  "UNKNOWN_EXTERNAL_EFFECT",
  "AGENT_UNKNOWN_EXTERNAL_EFFECT",
  "ASR_USAGE_UNKNOWN",
  "ASR_RESPONSE_UNKNOWN",
  "ASR_HTTP_UNKNOWN",
  "CORRECTION_USAGE_UNKNOWN",
  "CORRECTION_RESPONSE_UNKNOWN",
  "CORRECTION_HTTP_UNKNOWN",
  "PROMPT_REVIEW_UNKNOWN_USAGE",
  "PROVIDER_TIMEOUT_AFTER_SEND",
  "PROVIDER_RESPONSE_LOST",
  "ANALYSIS_PRIOR_USAGE",
  "CORRECTION_PRIOR_USAGE",
  "READING_PRIOR_USAGE",
  "PROMPT_REVIEW_PRIOR_USAGE",
]);

const promptDrivenTasks = new Set([
  "live_segment.correct",
  "transcript.reading_layout",
  "live.topics",
  "live.summary",
  "live.partial_report",
]);

export function needsReconciliation(task: Task, error?: string | null) {
  const review = task.context?.review_detail;
  return (
    task.context?.historical_state === "RECONCILING" ||
    !!review?.baseline.cost_unknown ||
    !!review?.candidate.cost_unknown ||
    Boolean(task.context?.bills?.some((bill) => bill.unknown)) ||
    uncertainCalls.has(task.reason ?? "") ||
    uncertainCalls.has(error ?? "")
  );
}

// 任务中心由服务端核验交付、引用和费用后返回 SUCCESS。缓存里的预览、版本号
// 和评测校验结果不具备同等证据，不能让列表、详情和统计产生三种判定。
export function taskDisplayState(task: Task, error?: string | null) {
  if (task.context?.historical_state === "RECONCILING") {
    if (task.context.bills?.some((bill) => bill.unknown) && task.context.reconciliation_kind)
      return "BILLING_PENDING";
    switch (task.context.reconciliation_kind) {
      case "BILLING":
        return "BILLING_PENDING";
      case "CLOSED":
        return "MANUALLY_CLOSED";
      case "DELIVERY":
        return "DELIVERY_PENDING";
      case "DELIVERED":
        return "DELIVERED_PENDING";
      case "OTHER":
        return "OTHER_PENDING";
      default:
        return "RECONCILE";
    }
  }
  if (
    ["FAILED", "RETRY_WAITING", "CANCELLED", "SUCCESS", "PARTIAL_SUCCESS"].includes(task.state) &&
    needsReconciliation(task, error)
  )
    return "RECONCILE";
  if (
    task.state === "CANCELLED" &&
    task.reason === "input_superseded" &&
    task.context?.replacement_task_id &&
    task.context.replacement_task_id.toLowerCase() !== task.id.toLowerCase() &&
    /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(task.context.replacement_task_id)
  )
    return "REPLACED";
  if (
    task.state === "FAILED" &&
    (task.context?.historical_state === "RECOVERED" ||
      task.context?.scope?.split(" · ").includes("历史失败，已恢复"))
  )
    return "RECOVERED";
  if (task.state === "FAILED" && task.context?.exception_status) {
    if (task.context.archived) return "ARCHIVED";
    if (task.context.exception_status === "SOURCE_LOST") return "SOURCE_LOST";
  }
  if (task.state !== "SUCCESS" && task.state !== "PARTIAL_SUCCESS") return task.state;
  if (task.missing_inputs.length || task.reason === "PUBLICATION_FAILED") return "UNDELIVERED";
  return task.state;
}

export function visibleSession(task: Task) {
  const id = task.context?.live_session_id;
  return id && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id) ? id : null;
}

export function safeErrorCode(code?: string | null) {
  return code && /^[a-z][a-z0-9_]{0,79}$/i.test(code) ? code : null;
}

export function isPlatformAuth(task: Task) {
  return (
    task.reason === "platform_authorization_required" || task.reason === "awaiting_authorization"
  );
}

export const billingCheckAdvice =
  "有费用尚未结清，请先核对该笔预留和供应商账单，确认前请勿重复提交。";
export const executionCheckAdvice = "请先核对原任务的执行、原调用和交付记录，确认前请勿重复提交。";

interface Guidance {
  advice: string;
  destination?: "平台授权" | "外部服务" | "用量与费用" | "提示词工程" | "直播详情";
}

export function taskGuidance(task: Task, error?: string | null): Guidance | null {
  if (needsReconciliation(task, error)) {
    if (task.context?.simulated || task.kind === "ai.fake") {
      return { advice: "模拟调用结果未确认，请检查执行记录。模拟用量和费用不计入实际统计。" };
    }
    switch (taskDisplayState(task, error)) {
      case "MANUALLY_CLOSED":
        return null;
      case "BILLING_PENDING":
        return {
          advice: billingCheckAdvice,
          destination: "用量与费用",
        };
      case "DELIVERED_PENDING":
        return {
          advice:
            "后续任务已交付，无需重做。原响应仍未确认，人工按上限核账的金额为估算。请勿重复提交。",
        };
      case "DELIVERY_PENDING":
        return {
          advice:
            "原响应未确认，费用已按上限估算。请核对本次交付，旧稿不能证明新版已发布。请勿重复提交。",
        };
      case "OTHER_PENDING":
        return { advice: executionCheckAdvice };
    }
    const bills = task.context?.bills;
    if (
      task.context?.historical_state === "RECONCILING" &&
      bills?.length &&
      bills.every(
        (bill) =>
          !bill.pending && !bill.unknown && !bill.estimated && typeof bill.amount === "string",
      )
    ) {
      return {
        advice: "已登记账单有结算金额，仍需核对外部调用结果和发布记录。请勿重复提交。",
        destination: "用量与费用",
      };
    }
    return {
      advice: "请在用量与费用的「调用记录」中逐笔核对费用。确认前请勿重复提交。",
      destination: "用量与费用",
    };
  }
  const display = taskDisplayState(task, error);
  if (display === "ARCHIVED") return null;
  if (display === "SOURCE_LOST")
    return { advice: "已登记的音频已删除。请先核实是否有备份，缺失内容无法直接补转写。" };
  if (
    display === "FAILED" &&
    task.context?.exception_status === "REPROCESS" &&
    !visibleSession(task)
  )
    return { advice: "直播记录不可见。可在任务详情核对来源、已有结果和用量。" };
  if (display === "UNDELIVERED" && task.missing_inputs.length)
    return { advice: "请核对缺失输入和已有结果的覆盖范围。" };
  if (
    display === "SUCCESS" ||
    display === "RECOVERED" ||
    task.state === "CANCELLED" ||
    (task.control !== "none" && task.state !== "FAILED" && task.state !== "PARTIAL_SUCCESS")
  )
    return null;
  if (task.state === "RETRY_WAITING") {
    return { advice: "请等待系统自动重试，无需重复提交。若多次失败，请查看执行记录。" };
  }
  if (task.state === "WAITING_DEPENDENCY") {
    return { advice: "请等待前置任务结束，已生成的结果仍可查看。" };
  }
  if (
    display !== "UNDELIVERED" &&
    !["FAILED", "PARTIAL_SUCCESS", "WAITING_AUTH", "WAITING_BUDGET"].includes(task.state)
  )
    return null;

  if (isPlatformAuth(task)) {
    return {
      advice: "请在平台授权面板检查对应账号的授权状态，按提示完成验证。",
      destination: "平台授权",
    };
  }
  const review = task.kind === "prompt.test" || task.kind.startsWith("prompt.test.");
  const session = visibleSession(task);
  const live = (advice: string): Guidance =>
    session && !review
      ? { advice: advice + " 可在直播详情核对处理进度和缺口。", destination: "直播详情" }
      : review
        ? { advice, destination: "提示词工程" }
        : { advice };
  const fallback = (advice: string): Guidance =>
    review || promptDrivenTasks.has(task.kind)
      ? { advice, destination: "提示词工程" }
      : live(advice);
  // 历史尝试保留通用错误码，任务读取投影能按已知原因提供更具体的建议。
  if (task.reason === "READING_LAYOUT_INPUT_CHANGED")
    return live("请核对最新逐字稿的分段结果，旧版本无需重试。");
  if (task.reason === "SUMMARY_CITATIONS_MISSING")
    return live("请核对后续分章是否已用原文摘录补全。");
  switch (error || task.reason) {
    case "analysis_model_unavailable":
    case "ASR_CONFIG_CHANGED":
    case "PROVIDER_UNAUTHORIZED":
    case "PROVIDER_NOT_FOUND":
    case "PROVIDER_CAPABILITY_UNAVAILABLE":
      return {
        advice: "请在外部服务中核对该阶段的模型配置、服务能力和凭据状态。",
        destination: "外部服务",
      };
    case "ASR_HTTP_REJECTED":
    case "CORRECTION_HTTP_REJECTED":
      return {
        advice: "服务拒绝了请求，请检查对应服务的调用条件及凭据状态。",
        destination: "外部服务",
      };
    case "ASR_CURRENCY_MISMATCH":
    case "unknown_price":
    case "PROVIDER_PRICE_UNKNOWN":
    case "TOOL_PRICE_UNKNOWN":
      return { advice: "请在外部服务中核对对应服务的价格和计费币种。", destination: "外部服务" };
    case "PROMPT_NOT_FOUND":
    case "PROMPT_NOT_PUBLISHED":
    case "PROMPT_VARIABLE_INVALID":
    case "PROMPT_TEMPLATE_UNSAFE":
    case "PROMPT_REVIEW_SOURCE_UNAVAILABLE":
    case "OUTPUT_SCHEMA_INVALID":
    case "CORRECTION_DECISION_INVALID":
    case "CORRECTION_REFERENCE_INVALID":
      return {
        advice: "请在提示词工程中找到对应场景，核对模板版本、输入变量与输出校验要求。",
        destination: "提示词工程",
      };
    case "MEDIA_MISSING":
    case "AUDIO_MISSING":
    case "ASR_MEDIA_INVALID":
    case "ASR_INPUT_INVALID":
    case "ASR_SEQUENCE_CONFLICT":
    case "ASR_NOT_AUTHORIZED":
    case "CORRECTION_INPUT_INVALID":
    case "INVALID_CORRECTION_INPUT":
    case "READING_LAYOUT_INPUT_INVALID":
    case "terminal_available_no_usable_input":
    case "fanin_barrier_no_usable_input":
      return live("请检查所需音频或逐字稿是否可用。");
    case "READING_LAYOUT_STALE":
      return live(
        "逐字稿在任务执行前已更新，旧版本已被拦截且未调用模型。请稍后核对是否已按最新版本生成分段任务，无需补传音频或手工重试。",
      );
    case "READING_LAYOUT_FAILED":
    case "READING_LAYOUT_INVALID":
      return live("本次分段未生效，逐字稿原文保留。请核对同一段逐字稿是否已有更新的分段结果。");
    case "INVALID_ANALYSIS":
      return live("本次分析未通过校验。请核对本场使用的逐字稿、引用和后续任务。");
    case "success_dependency_not_successful":
    case "dependency_failed":
      return live("请先检查前置任务的执行结果和缺失输入。");
    case "STALE_PARTIAL_REPORT":
    case "STALE_TIMELINE_INPUT":
      return live("处理依据已变化，请核对最新版本。");
    case "SUMMARY_TRUNCATED":
      return live("总结输出达到长度上限，请核对已生成的章节和费用。");
    case "PUBLICATION_FAILED":
      return live("总结已生成，但输入版本、引用或发布校验未通过；请核对处理结果和发布记录。");
  }
  if (task.state === "WAITING_AUTH")
    return { advice: "请查看执行记录，确认需要授权的服务或工具。" };
  if (task.state === "WAITING_BUDGET")
    return { advice: "请查看执行记录中的费用等待原因，确认前请勿重复提交。" };
  if (task.missing_inputs.length) return live("请核对缺失输入和已有结果的覆盖范围。");
  return fallback("请查看执行记录，核对任务编号和错误码。");
}
