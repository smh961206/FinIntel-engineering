# 抖音与 B站内容获取接口参考

- 日期：2026-12-14
- 范围：视频、图文、文章、动态和历史分页的 POC-03 接口候选
- 性质：研究记录，不是平台正式 API 契约
- 真实平台请求：仅使用既有 Stage B/B2 授权证据，本文件编写期间未发起新请求

## 1. 来源与可信度

本记录综合以下来源：

- 用户提供的 ChatGPT 分享页，仅作为接口线索；其许可状态未确认，不能复制其中的代码或把描述当成官方规范。
- POC-03 在用户授权范围内观察到的平台页面及脱敏 JSON 响应。
- 用户于 2026-12-14 指定的 `smh961206/DouyinLiveRecorder@f731dd28`。该版本为 MIT，
  只参考作品请求、分页、身份核对和错误隔离；许可证和复用门禁按 `fixtures/references.yaml`
  执行，禁止复制源码或依赖。

接口路径、字段和分类结论只在列出的平台版本、授权账号和样本范围内有效。平台页面结构变化时，Adapter 必须返回 `SCHEMA_CHANGED` 或 `UNSUPPORTED_FEATURE`，不能伪造成功或静默返回空数据。

## 1.1 已选采集通道

- 抖音作品使用授权浏览器模拟正常主页访问，Adapter 监听页面实际产生的首方 JSON 响应。
  只接受 `/aweme/v1/web/aweme/post/`、`/aweme/v1/web/aweme/detail/` 和
  `/aweme/v1/web/user/profile/other/`；不解析推荐卡或作品 DOM。
- B站作品直接在加密会话内请求首方 API。动态列表以
  `/x/polymer/web-dynamic/v1/feed/space` 为准，视频详情和分 P 使用
  `/x/web-interface/view`；平台字幕探测已按 ADR-019 移除。不把页面推广态或 DOM 当作接口真相。
- POC-03 Stage B3 与正式 PlatformAdapter 使用相同通道、DTO、身份核对和错误语义。
  正式业务层不得直接调用这些 URL。

## 2. 已验证接口

| 平台 | 用途 | 观察到的接口 | 已验证字段 | 真实证据 | 状态 |
|---|---|---|---|---|---|
| 抖音 | 作品列表、历史分页和增量游标 | `/aweme/v1/web/aweme/post/` | `aweme_list`、`has_more`、`max_cursor`、`aweme_id`、`desc`、`create_time`、`is_top`、`images`、`video`、`aweme_type` | 3 个响应页、最近 5 条、3 条置顶旧内容、游标和 `has_more` | PARTIAL_PASS |
| 抖音 | 作品详情 | `/aweme/v1/web/aweme/detail/` | `aweme_detail`、作者、图片和视频元数据 | 2 条真实视频详情；`image_count=0`、`video_metadata_observed=true` | PARTIAL_PASS：仅视频详情 |
| B站 | 投稿视频列表（历史候选） | `/x/space/wbi/arc/search` | `data.list.vlist`、`bvid`、`title`、`created` | 最近 5 个视频 ID，实际打开 2 个视频页 | 历史 PARTIAL_PASS；新通道改用动态 feed |
| B站 | 作品 feed（选定） | `/x/polymer/web-dynamic/v1/feed/space` | `data.items`、`offset`、`has_more`、`modules.module_dynamic`、`major.archive/draw/opus/article` | 接口已观察；离线归一化契约已实现，真实 B3 详情仍待验收 | PARTIAL_PASS |

## 3. 候选字段映射

### 抖音

当前 POC 只按可观察内容保守分类：

- `images` 非空：`IMAGE_TEXT`
- `images` 为空且 `video` 存在：`VIDEO`
- 两类都不存在：`TEXT_POST`

`aweme_type` 已作为原始平台字段保存，但尚未取得文章或图文的真实详情样本，因此不得把某个数字硬编码为“文章”。详情路由契约为视频 `video`、图文 `note`、文章 `article`；文章精确接口、正文结构和图文字段仍需后续授权样本验证。

### B站

动态接口是 ADR-017 选定的 B站作品列表通道。映射如下，真实字段仍需授权样本确认：

| 映射位置 | 类型 | 当前状态 |
|---|---|---|
| `major.archive` | 视频动态 | 已实现离线归一化；视频详情改走 view/player API |
| `major.draw.items` | 图片动态/图文 | 已实现离线图片顺序与 host 归一化 |
| `major.opus` | 新版 Opus 图文 | 已实现离线摘要/图片归一化 |
| `major.article` | 文章动态 | 列表离线归一化；详情已实现 `/x/article/view?id=`、ID 校验和安全 HTML 正文/图片解析，真实样本待验证 |

B站旧文章列表接口 `/x/space/wbi/article` 仅保留为历史观察，不再是 Stage B3 作品列表主路径。
当前目标只取得文章计数和用户页面截图；B站文章 view API 已离线接入，但仍没有可验收的
真实正文样本，因此保持 `PARTIAL_PASS`。

## 4. 可借用范围

可以借鉴的是公开客户端行为和字段发现方法：

- 从用户正常打开并获授权的页面响应中发现只读列表、详情、分页游标和置顶语义。
- 使用平台页面自身产生的请求上下文，不绕过验证码、访问控制、DRM 或平台限制。
- 按 ADR-015 不执行请求预算或主机白名单准入，但记录非阻断请求、主机、重定向和字节遥测。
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
| `smh961206/DouyinLiveRecorder` | `f731dd283fa3035695d809e9829a56c90ac959af` | MIT，`reference_only` | 仅参考作品 API、分页、身份核对和回退隔离；不复制代码、固定 Cookie 或签名实现 |
| 用户提供的 ChatGPT 分享页 | 未固定 | 未确认 | 仅作为线索；不复制代码 |

## 6. 尚未验证

- 抖音文章精确接口、类型字段、正文和更新时间。
- 抖音图文详情完整 DTO、图片顺序和可用媒体引用。
- B站文章正文、`major.opus` 完整字段、图片动态详情和文字动态详情。
- 历史游标提交后重启、失败不推进游标及置顶内容增量比较。
- 视频分 P、短链导入和内容删除后的错误映射；平台字幕不在采集范围。

因此 CAP-07 仍为 **PARTIAL_PASS**，不能用截图或候选路径替代真实 DTO 证据。
