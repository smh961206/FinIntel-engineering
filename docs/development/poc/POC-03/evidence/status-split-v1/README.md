# POC-03 Stage B3 目标与验收状态拆分

> 历史证据：本目录记录 ADR-028 之前的 B站验收样本。当前 B站图文验收已改为只读取
> `1279068310513647637`，不再要求 `type=1` 样本。

- 日期：2026-12-14（Asia/Shanghai）
- 范围：Stage B3 状态语义、离线测试和双平台真实复验
- 授权引用：`poc03-user-content-20261214-1404`
- 镜像：`finintel-poc03:status-split-20261214`
- 镜像摘要：`sha256:9d9db5c2df3f241d628acb3ac78343c9eae67bfb8f0598696c84df0440754ae0`

## 变更

Stage B3 不再用整套 POC 验收样本决定单次目标状态：

- `target_status`：本次主页身份、作品发现、类型判定和详情读取；
- `acceptance_status`：视频、图文、类型归一、文章和分页等完整 POC 样本覆盖；
- `status`：保持兼容，与 `target_status` 相同；
- `target_evidence` 与 `acceptance_evidence`：分别保存两组布尔证据；
- `evidence`：保留原验收证据字段，供既有报告兼容读取。

身份不匹配时两个状态均显式返回 `FAIL`。CLI 现在同时输出目标与验收状态。

## 检查

```text
./scripts/poc03_code_checks.sh
exit=0
ruff=passed
ruff_format=passed
mypy=passed
pytest=140 passed, 5 skipped, 15 subtests passed
```

```text
docker scout cves --only-severity critical,high \
  local://finintel-poc03:status-split-20261214
exit=0
critical=0
high=0
medium=0
low=0
packages=751
```

## 真实复验

B站仅提供 UID `2137589551`：

```text
target_status=PASS
acceptance_status=PARTIAL_PASS
identity_matches=true
publication_list=true
video_detail=true
part_or_cid=true
image_text_detail=false
opus_type_1_normalized_as_image_text=false
bilibili evidence sha256=2d0a2fc128279f52f48108786d48fe785c1dbd0896224a2739835670b18de8db
```

本次 B站主页返回的最近 5 条均为视频，目标级视频发现、类型和详情读取通过；未覆盖图文与
`type=1` 样本只降低整套验收状态，不再把目标状态改成 `PARTIAL_PASS`。

抖音使用目标 `sec_uid` 和三条指定内容：

```text
target_status=PASS
acceptance_status=PASS
identity_matches=true
video=COMPLETED/AWEME_DETAIL_API
image_text=COMPLETED/BROWSER_SSR_PACE_JSON
article=COMPLETED/AWEME_DETAIL_API
douyin evidence sha256=6ec5636a4e002b381ff9fd66a8821dbc8e24a443971b0aab07b30dd27953660d
```

## 未测与限制

- 原始运行 JSON 保存于本机临时目录，不进入 Git；
- 本次不替代正式 M2-01 持久游标、任务重试和产品 DTO 验收；
- B站本次本轮没有自然发现图文样本，因此真实运行中的完整验收仍为 `PARTIAL_PASS`。
