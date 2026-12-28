"""只允许固定错误分类进入任务、巡检和统计。严禁透传返回正文或网络异常。"""

from typing import Any

LABELS = {
    "CORRECTION_CONNECT_FAILED": "连接建立失败，未发送",
    "CHAT_CONNECT_TIMEOUT": "建立连接超时，未发送",
    "CHAT_POOL_TIMEOUT": "等待连接池超时，未发送",
    "CHAT_READ_TIMEOUT": "等待响应超时，原响应待核",
    "CHAT_WRITE_TIMEOUT": "发送超时，是否送达待核",
    "CHAT_PROTOCOL_ERROR": "响应传输中断或协议异常",
    "CHAT_NETWORK_ERROR": "发送或读取时连接异常",
    "CHAT_INVALID_JSON": "响应 JSON 无法解析",
    "CHAT_INVALID_SCHEMA": "响应字段不符合约定",
    "CHAT_BODY_LIMIT": "响应超过本地接收上限",
    "CORRECTION_RESPONSE_UNKNOWN": "供应商响应未确认",
    "CORRECTION_USAGE_UNKNOWN": "返回用量超出费用预留",
    "CORRECTION_HTTP_UNKNOWN": "HTTP 状态异常，费用待核",
    "CORRECTION_HTTP_REJECTED": "服务拒绝请求",
    "MODEL_TRUNCATED": "输出达到长度上限，未采用",
    "MODEL_INCOMPLETE": "模型输出未完成",
    "MODEL_JSON": "已收到回复，模型正文不是有效 JSON",
    "MODEL_SCHEMA": "已收到回复，模型输出结构不符合约定",
    "SUMMARY_CITATIONS_MISSING": "分章引用缺失",
    "MODEL_SEMANTIC": "已收到回复，业务或原文引用校验未通过",
    "AGENT_DEADLINE": "执行总时限已到，需核对在途请求",
    "PUBLISH_DEADLOCK": "本地发布死锁，事务已回滚",
    "PUBLISH_BUSY": "本地发布锁或并发冲突，事务已回滚",
    "PUBLISH_TEXT_PENDING": "校对或转写仍在进行，发布需复核",
}


def code_for(reason: object) -> str | None:
    if not isinstance(reason, str):
        return None
    token = reason.partition(":")[0]
    if token in LABELS:
        return token
    if reason.startswith("provider finish_reason="):
        return (
            "MODEL_TRUNCATED"
            if reason.startswith("provider finish_reason=length")
            else "MODEL_INCOMPLETE"
        )
    if reason.startswith("agent decision is invalid"):
        return "MODEL_JSON" if reason.endswith(": invalid_json") else "MODEL_SCHEMA"
    if reason.startswith("agent deadline expired while"):
        return "AGENT_DEADLINE"
    return None


def diagnostic(reason: object, fallback: str) -> str:
    return code_for(reason) or fallback


def failure_label(failure: Any) -> str:
    if not isinstance(failure, dict):
        return ""
    code = code_for(failure.get("reason"))
    if code:
        return LABELS[code]
    if (
        failure.get("code") == "PUBLICATION_FAILED"
        and failure.get("side_effect_state") == "confirmed"
    ):
        return "调用已确认，本地发布失败"
    return ""
