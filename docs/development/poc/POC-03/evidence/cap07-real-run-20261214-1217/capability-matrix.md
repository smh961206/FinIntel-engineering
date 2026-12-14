# CAP-07 真实能力矩阵

| 平台 | 能力 | 状态 | 证据 |
|---|---|---|---|
| B站 | 最近作品列表 | PASS | 最近 5 条；两次扫描 ID 集合一致 |
| B站 | 作品分类 | PASS | `major.type`：archive/article/opus/draw |
| B站 | 视频详情 | PASS | 2 条真实首方 view API 响应 |
| B站 | 分 P/CID | PASS | `view.pages[].cid` 可用 |
| B站 | Opus `type=1` | PASS（ADR-024 归一） | 统一 Opus API，正文和图片有效，输出 `IMAGE_TEXT` |
| B站 | Opus `type=0` | PASS（ADR-024 归一） | 统一 Opus API，图片顺序和正文有效，输出 `IMAGE_TEXT` |
| B站 | 作者身份 | PASS | 作品、视频、Opus UID 均为 `2137589551` |
| 抖音 | 最近作品列表 | PASS | 最近 5 条；两次扫描 ID 集合一致 |
| 抖音 | 历史分页/游标 | PASS | 5 页、57 条增量唯一条目 |
| 抖音 | 视频分类与详情 | PASS | `aweme/detail`，2 条真实视频 |
| 抖音 | 图文分类与详情 | PASS | `aweme_type/media_type/images` 分类；精确 ID SSR JSON |
| 抖音 | 文章分类与详情 | PASS | `article_info` 与 `aweme/detail` |
| 抖音 | 作者身份 | PASS | 手工图文和文章 `sec_uid` 均匹配目标主页 |
| 抖音 | 分 P | NOT_APPLICABLE | 未观察到兼容分 P 元数据；验收不要求 |
| 双平台 | 字幕 | NOT_IN_SCOPE | ADR-019 明确移除 |
| 双平台 | DOM 文本推断 | BLOCKED | 不作为成功或回退通道 |
