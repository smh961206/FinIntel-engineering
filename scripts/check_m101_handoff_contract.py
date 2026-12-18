"""离线比对接管候选契约、样本和演练 DTO，不访问服务。"""

from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from m101_web_handoff import Pointer
from openapi_spec_validator import validate
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "docs/development/M1-01/handoff.openapi.yaml"


def main() -> None:
    spec = yaml.safe_load(SPEC.read_text())
    validate(spec, base_uri=SPEC.as_uri())
    schema = spec["components"]["schemas"]["Pointer"]
    validator = Draft202012Validator({"components": spec["components"], **schema})
    for event in schema["examples"]:
        validator.validate(event)
        if Pointer.model_validate(event).model_dump() != event:
            raise ValueError("指针 DTO 与样本不一致")
    for invalid in (
        {"phase": "key"},
        {"x": 320},
        {"y": -1},
        {"sequence": True},
        {"sequence": 513},
        {"generation": "invalid"},
        {"script": "invalid"},
    ):
        sample = {**schema["examples"][0], **invalid}
        if validator.is_valid(sample):
            raise ValueError("契约接受了越界样本")
        try:
            Pointer.model_validate(sample)
        except ValidationError:
            continue
        raise ValueError("指针 DTO 接受了越界样本")
    print("通过：OpenAPI 3.1、3 个指针样本、7 个拒绝样本")


if __name__ == "__main__":
    main()
