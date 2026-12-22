"""Approved product service identities (ADR-046 and versioned AI model contract)."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

ServiceKey = Literal[
    "deepseek.asr",
    "deepseek.flash",
    "deepseek.pro",
    "deepseek.search",
    "deepseek.fetch",
    "deepseek.ocr",
    "hithink.financial",
    "tushare.financial",
    "longbridge.financial",
]
AShareProvider = Literal["hithink", "tushare"]
DEEPSEEK_CREDENTIAL_LOADED_KEY = "external_services.credentials.deepseek.loaded"


class ServiceDefinition(BaseModel):
    model_config = ConfigDict(frozen=True)
    key: ServiceKey
    name: str
    provider: str
    category: Literal["ai", "financial"]
    capabilities: tuple[str, ...]
    model_ids: tuple[str, ...] = ()
    endpoint: str
    purpose: str
    credential_fields: tuple[str, ...]
    poc: str | None = None
    qualification: str = ""


# Addresses and credential types come from the project's model and POC contracts.
SERVICES: tuple[ServiceDefinition, ...] = (
    ServiceDefinition(
        key="deepseek.asr",
        name="DeepSeek ASR",
        provider="deepseek",
        category="ai",
        capabilities=("asr",),
        endpoint="https://api.deepseek.com/v1/tools/asr",
        purpose="直播转写与作品音频转写",
        credential_fields=("API Key",),
        poc="POC-04",
    ),
    ServiceDefinition(
        key="deepseek.flash",
        name="DeepSeek Flash",
        provider="deepseek",
        category="ai",
        capabilities=("chat", "vision"),
        model_ids=("deepseek-flash",),
        endpoint="https://api.deepseek.com/chat/completions",
        purpose="逐字稿校对、语义分段、下播整场总结与视觉分析",
        credential_fields=("API Key",),
        poc="POC-04",
    ),
    ServiceDefinition(
        key="deepseek.search",
        name="DeepSeek Search",
        provider="deepseek",
        category="ai",
        capabilities=("search",),
        endpoint="https://api.deepseek.com/v1/tools/search",
        purpose="联网搜索与事实核验候选来源",
        credential_fields=("API Key",),
        poc="POC-07",
    ),
    ServiceDefinition(
        key="deepseek.fetch",
        name="DeepSeek Fetch",
        provider="deepseek",
        category="ai",
        capabilities=("fetch",),
        endpoint="https://api.deepseek.com/v1/tools/fetch",
        purpose="受控网页正文抓取与证据",
        credential_fields=("API Key",),
        poc="POC-07",
    ),
    ServiceDefinition(
        key="deepseek.ocr",
        name="DeepSeek OCR",
        provider="deepseek",
        category="ai",
        capabilities=("ocr",),
        endpoint="https://api.deepseek.com/v1/tools/ocr",
        purpose="财经图片、关键帧和公告文字识别",
        credential_fields=("API Key",),
        poc="POC-04",
    ),
    ServiceDefinition(
        key="deepseek.pro",
        name="DeepSeek Pro",
        provider="deepseek",
        category="ai",
        capabilities=("chat",),
        model_ids=("deepseek-v4-pro",),
        endpoint="https://api.deepseek.com/chat/completions",
        purpose="按需处理高复杂度财经推理",
        credential_fields=("API Key",),
        qualification="可选升级模型",
    ),
    ServiceDefinition(
        key="hithink.financial",
        name="同花顺 Financial-API",
        provider="hithink",
        category="financial",
        capabilities=("financial",),
        endpoint="https://fuyao.aicubes.cn",
        purpose="A 股行情、指数、财报与公司公告",
        credential_fields=("API Key",),
        poc="POC-07",
        qualification="A 股单选来源",
    ),
    ServiceDefinition(
        key="tushare.financial",
        name="Tushare",
        provider="tushare",
        category="financial",
        capabilities=("financial",),
        endpoint="https://api.tushare.pro/",
        purpose="A 股行情、指数、财报与公司公告",
        credential_fields=("Pro Token",),
        poc="POC-07",
        qualification="A 股单选来源",
    ),
    ServiceDefinition(
        key="longbridge.financial",
        name="Longbridge（长桥）",
        provider="longbridge",
        category="financial",
        capabilities=("financial",),
        endpoint="https://openapi.longbridge.com",
        purpose="港美股行情、财报与监管披露（只读）",
        credential_fields=("App Key", "App Secret", "Access Token"),
        poc="POC-07",
        qualification="港美股指定来源",
    ),
)


def service_key_for(provider: str, capability: str, model_id: str) -> ServiceKey | None:
    for service in SERVICES:
        if (
            service.provider == provider
            and capability in service.capabilities
            and (not service.model_ids or model_id in service.model_ids)
        ):
            return service.key
    return None
