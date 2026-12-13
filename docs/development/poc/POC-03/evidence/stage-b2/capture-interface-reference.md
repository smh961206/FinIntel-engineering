# 抖音与 B站内容获取接口参考

- 日期：2026-12-14
- 范围：视频、图文、文章、动态和历史分页的 POC-03 接口候选
- 性质：研究记录，不是平台正式 API 契约
- 真实平台请求：仅使用既有 Stage B/B2 授权证据，本文件编写期间未发起新请求

## 1. 来源与可信度

本记录综合以下来源：

- 用户提供的 ChatGPT 分享页，仅作为接口线索；其许可状态未确认，不能复制其中的代码或把描述当成官方规范。
- POC-03 在用户授权范围内观察到的平台页面及脱敏 JSON 响应。
- POC-00 已审计的参考仓库固定 commit；许可证和复用门禁仍按 `fixtures/references.yaml` 执行。

接口路径、字段和分类结论只在列出的平台版本、授权账号和样本范围内有效。平台页面结构变化时，Adapter 必须返回 `SCHEMA_CHANGED` 或 `UNSUPPORTED_FEATURE`，不能伪造成功或静默返回空数据。

## 2. 已验证接口

| 平台 | 用途 | 观察到的接口 | 已验证字段 | 真实证据 | 状态 |
|---|---|---|---|---|---|
| 抖音 | 作品列表、历史分页和增量游标 | `/aweme/v1/web/aweme/post/` | `aweme_list`、`has_more`、`max_cursor`、`aweme_id`、`desc`、`create_time`、`is_top`、`images`、`video`、`aweme_type` | 3 个响应页、最近 5 条、3 条置顶旧内容、游标和 `has_more` | PARTIAL_PASS |
| 抖音 | 作品详情 | `/aweme/v1/web/aweme/detail/` | `aweme_detail`、作者、图片和视频元数据 | 2 条真实视频详情；`image_count=0`、`video_metadata_observed=true` | PARTIAL_PASS：仅视频详情 |
| B站 | 投稿视频列表 | `/x/space/wbi/arc/search` | `data.list.vlist`、`bvid`、`title`、`created` | 最近 5 个视频 ID，实际打开 2 个视频页 | PARTIAL_PASS：详情 DTO 未完成 |
| B站 | 空间动态 | `/x/polymer/web-dynamic/v1/feed/space` | `data.items`、`modules.module_dynamic`、`major.draw.items`、`type`、`id_str` | 接口观察到；当前样本未形成可验收的图文/文章详情 | PARTIAL_PASS：字段候选 |

## 3. 候选字段映射

### 抖音

当前 POC 只按可观察内容保守分类：

- `images` 非空：`IMAGE_TEXT`
- `images` 为空且 `video` 存在：`VIDEO`
- 两类都不存在：`TEXT_POST`

`aweme_type` 已作为原始平台字段保存，但尚未取得文章或图文的真实详情样本，因此不得把某个数字硬编码为“文章”。文章精确接口、正文结构和图文字段仍需后续授权样本验证。

### B站

动态接口的候选映射如下，验收前必须逐项用真实响应样本确认：

| 候选位置 | 暂定类型 | 当前状态 |
|---|---|---|
| `major.archive` | 视频动态 | 候选，未形成真实详情样本 |
| `major.draw.items` | 图片动态/图文 | 代码已有保守候选解析，真实详情未完成 |
| `major.opus` | 新版 Opus 图文 | 候选，未完成字段和正文解析 |

B站旧文章列表接口 `/x/space/wbi/article` 的候选字段为 `data.articles[].id/title/publish_time`。当前目标只取得文章计数和用户页面截图，没有取得可验收的文章详情，因此保持 NOT_TESTED。

## 4. 可借用范围

可以借鉴的是公开客户端行为和字段发现方法：

- 从用户正常打开并获授权的页面响应中发现只读列表、详情、分页游标和置顶语义。
- 使用平台页面自身产生的请求上下文，不绕过验证码、访问控制、DRM 或平台限制。
- 所有请求在发出前经过 `RequestBudgetGuard`，同时统计浏览器资源、业务请求、媒体请求、重定向和媒体字节。
- Adapter 输出强类型 DTO，并保留来源链接、平台 ID、获取时间和原始响应证据引用。
- 失败、限流、登录失效和 Schema 变化使用显式错误；分页失败不得推进持久游标。

不应借用：

- 固定 Cookie、关闭 TLS 校验、复制浏览器签名算法、任意 Shell 字符串或直接访问未审计的私有接口。
- 自动关注、评论、点赞、收藏、投币、交易等写操作。
- 将当前字段位置直接写成正式公共 API；正式契约仍需 Adapter 隔离和真实回归样本。

## 5. 许可证与复用门禁

| 来源 | 固定版本 | 许可证/门禁 | 允许范围 |
|---|---|---|---|
| `ihmily/DouyinLiveRecorder` | `add187f8d8c7ff7d231fcbee45cbb4f1ed247d3a` | MIT，`reference_only` | 仅参考直播流选择逻辑；不复制源码、依赖或危险实现 |
| `douyin-monitor` | `7ec4852f56a09cdcdb1eb287b7b3fc45f2aa9a6c` | 缺少 LICENSE，`blocked` | 禁止读取或复制源码，禁止依赖复用 |
| `bili-video` | `f298f87cd94b992a3ba74a9955df71d41618bab1` | MIT，`logic_reference_only` | 仅参考逻辑；不复用生产依赖、SQLite 持久化或写操作 |
| 用户提供的 ChatGPT 分享页 | 未固定 | 未确认 | 仅作为线索；不复制代码 |

## 6. 尚未验证

- 抖音文章精确接口、类型字段、正文和更新时间。
- 抖音图文详情完整 DTO、图片顺序和可用媒体引用。
- B站文章正文、`major.opus` 完整字段、图片动态详情和文字动态详情。
- 历史游标提交后重启、失败不推进游标及置顶内容增量比较。
- 视频分 P、字幕、短链导入和内容删除后的错误映射。

因此 CAP-07 仍为 **PARTIAL_PASS**，不能用截图或候选路径替代真实 DTO 证据。
