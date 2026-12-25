"""按已登记的提示词场景选择一次调用所用的模型。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from finintel.ai.resources import PromptTemplateSpec

ChatModel = Literal["flash", "pro"]
SampleDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
# DeepSeek /models 对 deepseek-flash 与 deepseek-v4-pro 公布的最大单次输出。
# 这是供应商硬上限；请求仍受预算预留和上下文总长度约束。
MAX_ROUTE_OUTPUT_TOKENS = 393216


class RequestProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    model: ChatModel
    thinking: bool
    max_tokens: int = Field(ge=1, le=MAX_ROUTE_OUTPUT_TOKENS)
    timeout_seconds: int = Field(ge=1, le=600)
    upgrade_chars: int = Field(ge=0, le=1000000)
    comparisons: dict[SampleDigest, Literal["flash", "pro", "tie"]] = Field(max_length=100)

    @model_validator(mode="after")
    def require_evidence(self) -> "RequestProfile":
        votes = list(self.comparisons.values())
        if self.upgrade_chars and (
            self.model != "flash" or votes.count("pro") <= votes.count("flash")
        ):
            raise ValueError("按条件升级须以 Flash 为基础且 Pro 评测胜场更多")
        return self

    def choose(self, chars: int) -> ChatModel:
        return "pro" if self.upgrade_chars and chars >= self.upgrade_chars else self.model


class SummaryProfiles(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    chapter_page: RequestProfile
    chapter_merge: RequestProfile
    overview: RequestProfile
    detail: RequestProfile


class SceneRoute(RequestProfile):
    adaptive_pages: bool | None = Field(default=None, exclude_if=lambda value: value is None)
    split_detail: bool | None = Field(default=None, exclude_if=lambda value: value is None)
    profiles: SummaryProfiles | None = Field(default=None, exclude_if=lambda value: value is None)

    def resolve(self, profile: str | None) -> RequestProfile:
        if profile is None or self.profiles is None:
            return self
        if profile not in SummaryProfiles.model_fields:
            raise ValueError("未知总结画像")
        result: RequestProfile = getattr(self.profiles, profile)
        return result


def stored_route(value: object) -> object:
    """旧策略与任务的只读兼容；新发布的路由不再接受校对开关。"""
    if isinstance(value, dict) and "auto_apply" in value:
        return {key: item for key, item in value.items() if key != "auto_apply"}
    return value


class FrozenRoute(BaseModel):
    code: str
    revision: int
    route: SceneRoute

    _legacy_route = field_validator("route", mode="before")(stored_route)


class ModelScene(BaseModel):
    code: str
    name: str
    integration: Literal["pilot", "offline", "planned"]
    vision: bool
    defaults: SceneRoute


def default_route(code: str, thinking: bool = False) -> SceneRoute:
    if code == "PT-010":

        def flash(tokens: int, timeout: int, *, reasoning: bool = False) -> RequestProfile:
            return RequestProfile(
                model="flash",
                thinking=reasoning,
                max_tokens=tokens,
                timeout_seconds=timeout,
                upgrade_chars=0,
                comparisons={},
            )

        profiles = SummaryProfiles(
            chapter_page=flash(16384, 120),
            chapter_merge=flash(8192, 90),
            overview=flash(8192, 120, reasoning=True),
            detail=flash(16384, 180, reasoning=True),
        )
        return SceneRoute(**profiles.chapter_merge.model_dump(), profiles=profiles)
    pro = code in {"PT-016", "PT-018", "PT-019", "PT-022", "PT-023"}
    return SceneRoute(
        model="pro" if pro else "flash",
        thinking=pro or thinking or code in {"PT-014", "PT-017"},
        max_tokens=2500,
        timeout_seconds=45 if code in {"PT-025", "PT-026"} else 90,
        upgrade_chars=0,
        comparisons={},
    )


def model_scene(template: PromptTemplateSpec) -> ModelScene:
    return ModelScene(
        code=template.code,
        name=template.name,
        integration=template.integration,
        vision=template.model_role == "vision",
        defaults=default_route(template.code, template.thinking in ("enabled", True)),
    )
