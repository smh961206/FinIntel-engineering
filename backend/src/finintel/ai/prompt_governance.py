"""提示词业务规则归属与宿主协议的固定边界。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

PROMPT_OWNED_RULES = "prompt"
HOST_COMPATIBILITY_RULES = "host_compatibility"

DECISION_PROTOCOL = (
    "只返回一个严格 JSON 决策对象，不得返回额外文本。"
    '允许形式：{"decision":"tool","tool_name":"...","arguments":{...}}；'
    '{"decision":"final","output":{...}}；'
    '{"decision":"refuse","reason":"..."}。'
    "final.output 必须符合前面的任务输出 Schema。"
)

REPAIR_PROTOCOL = (
    "宿主结构化修复（唯一一次）：上一输出未通过校验。"
    "只返回修复后的完整 JSON 决策对象，不得改变已授权工具、作用域或事实。"
)

# 只有代码必须保证的平台协议可以固定在这里；业务写作要求必须随提示词版本冻结。
HOST_PROTOCOL_MESSAGES = (DECISION_PROTOCOL, REPAIR_PROTOCOL)

# 旧已发布版本仍依赖宿主补充这些业务要求。候选正文完整接管后才能切换归属，
# 避免把只做了小幅文字修改的旧版本误判为自包含模板。
_SELF_CONTAINED_RULES: dict[str, tuple[str, ...]] = {
    "PT-003": (
        "仅生成主题操作",
        "allowed_operations",
        "同一新锚点",
        "不连续的片段",
        "禁止把 local_key 当作 entry_ref",
    ),
    "PT-004": (
        "continuous_groups",
        "不得跨缺失区间",
        "每个独立区间",
        "约 3～5 分钟",
        "coverage_notes",
    ),
    "PT-010": (
        "compact",
        "常规详述",
        "精简详述",
        "三到五句",
        "不能只写一句概括",
        "未提供 edition",
    ),
}


def template_owns_business_rules(variables: Mapping[str, Any]) -> bool:
    """按冻结版本变量判断，不能用可变正文或当前清单覆盖历史任务。"""

    return variables.get("business_rules_source") == PROMPT_OWNED_RULES


def candidate_owns_business_rules(code: str, body: str, base_variables: Mapping[str, Any]) -> bool:
    """为旧基线创建的新候选只有在完整接管规则时才切换，已有自包含版本保持归属。"""

    if template_owns_business_rules(base_variables):
        return True
    required = _SELF_CONTAINED_RULES.get(code)
    if required is None:
        return False
    return all(item in body for item in required)


def without_legacy_requirements(
    payload: Mapping[str, Any], variables: Mapping[str, Any]
) -> dict[str, Any]:
    """模板已接管时移除旧宿主要求；未接管版本原样保留以复核历史输入。"""

    if not template_owns_business_rules(variables):
        return dict(payload)
    return {key: value for key, value in payload.items() if key != "requirements"}


__all__ = [
    "DECISION_PROTOCOL",
    "HOST_COMPATIBILITY_RULES",
    "HOST_PROTOCOL_MESSAGES",
    "PROMPT_OWNED_RULES",
    "REPAIR_PROTOCOL",
    "candidate_owns_business_rules",
    "template_owns_business_rules",
    "without_legacy_requirements",
]
