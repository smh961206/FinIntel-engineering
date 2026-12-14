# CAP-07 作品获取验收执行手册

## 验收范围

CAP-07 只要求作品发现、分页、平台 ID、视频/图文/文章详情及适用分 P。B站 Opus 按
ADR-024 全部归一为图文；抖音文章仍使用 `ARTICLE`。平台字幕已按 ADR-019 移除。

## 当前状态

`PASS（POC-03 内容获取范围）`

Stage B3 状态分级：

- `target_status`/`status` 只判断本次目标主页身份、作品发现和实际详情读取是否完成；
- `acceptance_status` 判断整套 POC 样本是否全部覆盖；B站图文从独立 Opus feed 动态
  验收最近一条新版图文，不要求 `type=1` 历史专栏形态，也不绑定固定 Opus ID；
- `target_evidence` 和 `acceptance_evidence` 分别保存两组布尔证据，禁止再用未覆盖的
  其他类型样本覆盖本次目标成功结论。

已完成：

- 两平台真实作品列表和身份校验；
- 抖音多页、游标、置顶和视频详情；
- B站最近作品、视频详情和分 P；
- B站统一 Opus 详情接口；
- B站 `major.type`、抖音 `aweme_type/media_type/images/article_info` 分类；
- 抖音视频 `video`、图文 `note`、文章 `article` 路由；
- 抖音图文首方 SSR JSON 精确 ID/作者回退；
- 抖音真实文章正文、图片顺序和作者校验。

POC 范围外：

- 产品级持久游标失败回滚、重复导入和内容更新版本由 M2-01 验收；
- 失败游标状态机已有离线测试，重复扫描已在真实运行中确认集合一致；
- 长期稳定性、72 小时和 linux/amd64 不在 CAP-07 本窗口。

## 真实验证步骤

### B站

1. 使用授权会话请求 `/x/space/wbi/arc/search`，验证 WBI 签名、`pn/ps` 分页和重复扫描。
2. 请求 `/x/polymer/web-dynamic/v1/opus/feed/space`，验证 `has_more` 及
   `offset=last opus_id`。
3. 选择 2 条视频验证 view API、CID 和分 P。
4. 在独立 Opus 候选池中按 feed 顺序选择最新 `IMAGE_TEXT`，请求
   `/x/polymer/web-dynamic/v1/opus/detail?id=<opus_id>`。
5. 校验 `data.item.id_str`、作者 UID 和列表 ID 一致。
6. 从 `modules` 提取纯文本和图片顺序，不渲染页面 HTML；新版图文应为 `type=0`，
   输出 `IMAGE_TEXT`，`opus_content_form=IMAGE_TEXT_OPUS`。
7. 验证正文长度、图片数量和图片主机已记录。

### 抖音

1. 使用授权 Chromium 打开目标主页，截取三个固定作品 JSON 路径。
2. 验证最近作品、至少 3 页、游标、置顶和重复扫描一致。
3. 选择至少 2 条视频，验证 `aweme/detail`。
4. 选择至少 1 条图文，打开 `note` 路由；优先使用
   `aweme/detail`，未触发时只从首方 `self.__pace_f` JSON 中读取精确
   `awemeId`，不解析 DOM 文本。
5. 选择至少 1 篇文章，打开 `article` 路由；必须从首方 JSON 观察到
   `article_info/article`、正文或图片字段。
6. 若实际文章路由不是 `article`，记录真实路由和 DTO，更新 Adapter，不使用猜测字段。

### 失败和幂等

- 强制一次分页/详情失败，确认不推进持久游标。
- 同一作品重复导入，确认平台 ID 幂等。
- 内容更新时生成新输入版本，不覆盖旧版本。

## 完成条件

所有必需内容类型均已有真实脱敏样本、稳定字段和显式失败路径，CAP-07 在 POC-03
内容获取范围标记 `PASS`。ADR-028 要求的动态新版图文已真实通过：从目标 UID 的独立
Opus feed 按顺序发现最新 `IMAGE_TEXT`，再以详情 ID、作者 UID、`type=0`、
`IMAGE_TEXT_OPUS`、正文或图片确认；不要求固定 Opus ID，也不要求 `type=1` 历史形态。
平台字幕不参与判定。产品级持久游标、重复导入和内容更新版本仍由 M2-01 在其依赖完成后
验收。
