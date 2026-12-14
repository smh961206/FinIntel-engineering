# POC-03 B站投稿双源离线证据

- 日期：2026-12-14（Asia/Shanghai）
- 范围：离线 fixture 与单元测试
- 真实平台访问：无
- 决策：ADR-022

## 通道

- 投稿视频：`GET /x/space/wbi/arc/search`
  - nav 获取 WBI `img_url/sub_url`
  - 本地生成 `wts/w_rid`
  - `pn/ps` 分页，读取 `data.list.vlist`
- 投稿图文：`GET /x/polymer/web-dynamic/v1/opus/feed/space`
  - `host_mid=<uid>&type=all`
  - 以 `data.has_more` 终止
  - 下一页 `offset` 使用上一页最后一项的 `opus_id`
- 不再调用 `/x/polymer/web-dynamic/v1/feed/space`
- 视频详情继续使用 `/x/web-interface/view`
- Opus 详情继续使用 `/x/polymer/web-dynamic/v1/opus/detail`；按 ADR-024，
  `type=1/0` 均归一为 `IMAGE_TEXT`

两个来源分别去重后按投稿时间合并，最多保留最近 5 条。分页状态和失败语义分别记录。

## GitHub 方案

- `mikf/gallery-dl@6eef3e3495d1f232d7d9bcfd75078e2d096dce68`
  - GPL-2.0
  - 只参考 `opus/feed/space` 的 `host_mid`、`offset=last opus_id`、`has_more`
- `yutto-dev/yutto@2d71f615972a2f584f11eaad5e7cd0e07f53e2d1`
  - GPL-3.0
  - 只参考 `/x/space/wbi/arc/search` 和 `pn/ps`
- `SocialSisterYi/bilibili-API-collect@cfc5fdd...`
  - CC-BY-NC-4.0
  - 仅作接口字段文档参考

均未复制源码或引入依赖，登记见 `poc/POC-03/fixtures/references.yaml`。

## 实际检查

在 `poc/POC-03`：

```text
./.venv/bin/ruff check finintel_poc03 tests
All checks passed!

./.venv/bin/ruff format --check finintel_poc03 tests
42 files already formatted

./.venv/bin/mypy
Success: no issues found in 42 source files

./.venv/bin/pytest -q
130 passed, 5 skipped, 15 subtests passed in 28.70s
```

完整 pytest 使用本机 `127.0.0.1` 回环端口，未访问真实平台。5 个跳过项均为本机
Playwright Chromium 不可用。

## 覆盖

- WBI `wts/w_rid` 生成；
- 空格使用 `%20`，不使用 `+`；
- arc `pn/ps` 分页；
- opus `has_more` 和 `offset=last opus_id`；
- 两源时间合并与最近 5 条截断；
- 当前 POC 代码无空间动态 feed 调用；
- 视频封面签名 query 不进入公开 canonical URL。

## 未测

- 本次未访问真实 B站接口；
- 真实 WBI 风控、`-352/HTTP 412`、真实分页数量和多种 Opus 形态样本；
- 正式 M2-01 Adapter 尚未实现。
