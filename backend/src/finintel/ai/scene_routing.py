"""按已登记的提示词场景选择一次调用所用的模型。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from finintel.ai.resources import PromptTemplateSpec

ChatModel = Literal["flash", "pro"]
SampleDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
# DeepSeek /models 对 deepseek-flash 与 deepseek-v4-pro 公布的最大单次输出。
# 这是供应商硬上限；请求仍受预算预留和上下文总长度约束。
MAX_ROUTE_OUTPUT_TOKENS = 393216


class SceneRoute(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    model: ChatModel
    thinking: bool
    max_tokens: int = Field(ge=1, le=MAX_ROUTE_OUTPUT_TOKENS)
    timeout_seconds: int = Field(ge=1, le=600)
    upgrade_chars: int = Field(ge=0, le=1000000)
    comparisons: dict[SampleDigest, Literal["flash", "pro", "tie"]] = Field(max_length=100)

    @model_validator(mode="after")
    def require_evidence(self) -> "SceneRoute":
        votes = list(self.comparisons.values())
        if self.upgrade_chars and (
            self.model != "flash" or votes.count("pro") <= votes.count("flash")
        ):
            raise ValueError("按条件升级须以 Flash 为基础且 Pro 评测胜场更多")
        return self

    def choose(self, chars: int) -> ChatModel:
        return "pro" if self.upgrade_chars and chars >= self.upgrade_chars else self.model


class ModelScene(BaseModel):
    code: str
    name: str
    integration: Literal["pilot", "offline", "planned"]
    vision: bool
    defaults: SceneRoute


def model_scene(template: PromptTemplateSpec) -> ModelScene:
    pro = template.code in {"PT-010", "PT-016", "PT-018", "PT-019", "PT-022", "PT-023"}
    return ModelScene(
        code=template.code,
        name=template.name,
        integration=template.integration,
        vision=template.model_role == "vision",
        defaults=SceneRoute(
            model="pro" if pro else "flash",
            thinking=pro
            or template.thinking in ("enabled", True)
            or template.code in {"PT-014", "PT-017"},
            max_tokens=2500,
            timeout_seconds=45 if template.code in {"PT-025", "PT-026"} else 90,
            upgrade_chars=0,
            comparisons={},
        ),
    )
