# Web 当前入口与处理阶段

本页从仓库代码生成。运行 `pnpm --dir apps/web docs:sync` 更新，勿手改。部署和验收状态见[开发进度](../development/progress.yaml)。

## 导航

[M0-08](../development/backlog.yaml) 的侧栏与搜索默认隐藏规划占位，打开「显示规划中页面」后可查看说明。页面已接入仅说明有业务入口。实际数据与操作仍受权限、配置和任务状态限制。关联任务指向[开发计划](../development/backlog.yaml)，不代表任务已验收。

| 分组 | 页面 | 路径 | 状态 | 关联任务 |
|---|---|---|---|---|
| 工作台 | 总览 | `/` | 已接入 | M0-05、M1-02、M1-06、M1-08 |
| 工作台 | 通知中心 | `/notifications` | 已接入 | M1-09 |
| 采集管理 | 博主管理 | `/creators` | 已接入 | M1-01 |
| 采集管理 | 直播中心 | `/live` | 已接入 | M1-02、M1-03、M1-04、M1-07 |
| 采集管理 | 内容中心 | `/contents` | 规划占位 | M2-05 |
| 财经情报 | 情报中心 | `/intelligence` | 规划占位 | M3-02、M3-03 |
| 财经情报 | 观点追踪 | `/views` | 规划占位 | M3-04 |
| 研究分析 | AI 研究助手 | `/research` | 规划占位 | M4-02 |
| 研究分析 | 知识库 | `/knowledge` | 规划占位 | M4-01 |
| 研究分析 | 报告中心 | `/reports` | 规划占位 | M4-03 |
| 工程管理 | 任务中心 | `/tasks` | 已接入 | M0-04、M1-08 |
| 工程管理 | 提示词工程 | `/prompts` | 已接入 | M3-00、M3-01 |
| 工程管理 | 词库工程 | `/glossary` | 已接入 | M1-03 |
| 系统管理 | 系统设置 | `/settings` | 已接入 | M0-03、M1-06 |

## 直播阅读

- 在播页签按顺序为时间轴、逐字稿。
- 确认下播后按顺序为总结、时间轴、逐字稿。未指定目标且没有有效的已保存选择时默认打开逐字稿。

## 提示词工程

目录仅显示满足接入状态要求的业务模板。真实评测还需处于试用状态并通过服务端授权、样本与预算校验。任务可评测不代表业务自动调用已获授权。

| 业务模板 | 真实评测任务 | 任务名称 |
|---|---|---|
| PT-025 | prompt.test.correction | 逐字稿校对 A/B 评测 |
| PT-026 | prompt.test.reading | 语义分段 A/B 评测 |
| PT-003 | prompt.test.topics | 实时主题时间轴 A/B 评测 |
| PT-010 | prompt.test.summary | 下播整场总结 A/B 评测 |
| PT-027 | prompt.test.partial_report | 阶段报告 A/B 评测 |

## PT-010 下播整场总结

- 模板编辑分区为全文、分章、综述、补充、详述。
- 离线回放默认选中概览。旧版输入仅在识别后追加综述（旧版）或补充（旧版）。

| 请求标识 | 阶段 | 离线回放 | 用途 |
|---|---|---|---|
| chapter_page | 分章分页 | 自动识别，只读 | 按原文分页整理分章，完整保留每个锚点 |
| chapter_merge | 中间归并 | 自动识别，只读 | 摘要过多时合并层级，供概览使用 |
| overview | 概览 | 可切换 | 一次生成综述与补充，分别展示 |
| detail | 详述 | 可切换 | 按主题展开，保留完整原文依据 |

## 任务中心筛选项

| 分组 | 任务标识 | 名称 |
|---|---|---|
| 直播处理 | live_segment.asr | 直播转写 |
| 直播处理 | live_segment.correct | 逐字稿校对 |
| 直播处理 | transcript.reading_layout | 语义分段 |
| 直播处理 | live.topics | 实时主题时间轴 |
| 直播处理 | live.summary | 下播整场总结 |
| 提示词评测 | prompt.test | 提示词样本回放 |
| 提示词评测 | prompt.test.correction | 逐字稿校对 A/B 评测 |
| 提示词评测 | prompt.test.reading | 语义分段 A/B 评测 |
| 提示词评测 | prompt.test.topics | 实时主题时间轴 A/B 评测 |
| 提示词评测 | prompt.test.summary | 下播整场总结 A/B 评测 |
| 提示词评测 | prompt.test.partial_report | 阶段报告 A/B 评测 |
| 辅助任务 | live_segment.classify_entities | 财经实体识别 |
| 辅助任务 | live.partial_report | 阶段报告 |
| 辅助任务 | live.partial_report.index | 报告索引 |
