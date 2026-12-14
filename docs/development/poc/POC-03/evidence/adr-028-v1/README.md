# POC-03 ADR-028 动态新版图文验收

- 日期：2026-12-14（Asia/Shanghai）
- 授权引用：`poc03-user-content-20261214-1404`
- 目标 UID：`2137589551`
- 新版图文示例：`1279068310513647637`（仅用于识别格式，不是固定验收 ID）
- 镜像：`finintel-poc03:adr028-v3-20261214`
- 镜像摘要：`sha256:bee0252f3d267db0176c54f6b7e3a2de022af900915e88e84def77fd6d500677`

## 决策

ADR-028 取消 POC-03 对 B站 Opus `type=1` 历史形态的验收门槛。后续图文验收要求：

1. 从 UID `2137589551` 的 `/x/polymer/web-dynamic/v1/opus/feed/space` 独立 Opus
   候选池中，按 feed 顺序选择最新 `IMAGE_TEXT`；
2. 按本次发现的 Opus ID 请求 `/x/polymer/web-dynamic/v1/opus/detail`；
3. 校验详情 ID、作者 UID，并取得正文或图片；
4. 详情必须为新版图文 `type=0`、`IMAGE_TEXT_OPUS`，对外类型统一为 `IMAGE_TEXT`。

`1279068310513647637` 不是验收常量；它只说明新版图文的数据形态。

## 实现

- 视频与 Opus 合并后的最近 5 条不再用于选择 B站图文验收样本；
- `collect_bilibili_publications` 保留独立 Opus 候选池，并按 feed 顺序选择最新图文；
- 即使最近 5 条全部是视频，也能单独发现并读取最新 Opus；
- B站 `acceptance_evidence` 删除 `opus_type_1_normalized_as_image_text`；
- 新增 `new_image_text_discovered`，并校验所选 Opus 的 `type=0` 详情；
- ADR-024 的防御性归一逻辑保留，但 `type=1` 不再主动查找或作为验收门槛。

## 检查

```text
./scripts/poc03_code_checks.sh
exit=0
ruff=passed
ruff_format=passed
mypy=passed
pytest=149 passed, 5 skipped, 15 subtests passed
```

```text
docker scout cves --only-severity critical,high \
  local://finintel-poc03:adr028-v3-20261214
exit=0
critical=0
high=0
medium=0
low=0
packages=751
```

## 真实运行

```text
target_status=PASS
acceptance_status=PASS
expected_uid=2137589551
actual_uid=2137589551
identity_matches=true
new_image_text_discovered=true
selected_feed_position=first
selected_image_text_id=1279068310513647637
kind=IMAGE_TEXT
opus_type=0
opus_content_form=IMAGE_TEXT_OPUS
body_text_length=551
image_count=1
author_mid=2137589551
detail_status=OPUS_DETAIL_API
evidence_sha256=65fa196e1e00ff7dfe68160bbb1b41878b21da53a502321cea9ab971d237ee29
```

本次 feed 最新项仍是用户提供的示例 ID，但代码不依赖该值；feed 内容变化后会读取新的最新项。
原始运行 JSON 保存在本机临时目录，不进入 Git。
