# Prompt Engineering V0.4

> V0.5 状态同步：ARCH-43～56 已确认，所有 AI POC 与阈值实测要求保留；以下 V0.4 技术内容保持不变，任务/API 参见 V0.5 架构文档。

## 1. 目录与运行方式

`prompts/manifest.yaml` 是种子清单，PT-001～022 来自 PRD，PT-023 研究规划和 PT-024 事件匹配是辅助模板建议。PT-025 为 ADR-153 受控实时财经候选校对，保留 PT-001/002 的全文编辑输出契约。每项绑定任务文件、输出 Schema、模型角色、输入 payload 必填键、工具白名单和模式。全局及财经层在 `prompts/layers/`。部署时导入数据库草稿，测试通过后发布；仓库种子不得在升级时覆盖用户在线编辑版本。模板正文 Markdown 仅作为指令文本，不是可执行代码。

编译顺序：不可覆盖 host 安全规则 → 全局层 → 财经层 → 任务层 → 有界的博主偏好 → 用户偏好 → 结构化 Schema 约束 → 动态数据。权限和安全属于应用强制策略，模板修改无法覆盖。系统消息只包含受信任规则及任务模板，博主配置/用户偏好/历史资料和工具结果按数据消息序列化（JSON 编码，不将数据嵌入模板源）。

固定变量：task_code、mode、as_of、knowledge_cutoff、payload、anchors、evidence、entities、glossary、creator_context、user_preferences、missing_ranges。遵循 `schemas/ai/prompt-input.schema.json`，额外按 manifest 验证 payload 必填键；payload 子对象由任务的 Pydantic DTO 验证，本轮尚未提供全部 DTO 的独立输入 Schema。采用 StrictUndefined、变量白名单、只允许简单占位符；不允许运行用户提供的 Jinja 循环、宏、属性访问、include、调用或表达式。推荐固定 host formatter 直接序列化 envelope；Jinja2 仅用于可信静态模板，非必要不运行模板语言。图片输入由 Vision adapter 传入真实图像内容块，文本 envelope 仅引用已登记 image_ref。

## 2. 版本发布

每个运行冻结 prompt version id、glossary version id、输出 schema $id/hash、model_config_snapshot、输入版本、模板编译器版本、最终请求参数；可回溯。草稿保存→变量/Schema lint→历史样本测试→人工确认→事务发布（旧版 retired）→新任务才使用。回滚生成新版本，不修改旧发布正文。模板、词库和配置改动使相应阶段复用 config_signature 变化；不重跑无关 ASR。用户编辑生成结果属于 DocumentVersion，不等同于修改 prompt。提示词测试默认不写正式情报，不改变真实知识库；付费测试照常走预算门。

### 2.1 已保存草稿的丢弃（M3-01）

丢弃需要确认目标版本及当前发布版。服务端锁定所属模板，核对 ETag 和发布基线，通过后将草稿状态从 `draft` 改为 `discarded`，同一事务写入幂等回执和审计。已发布版本和曾发布的 `retired` 历史版本不允许丢弃。旧请求不能覆盖新的发布结果。

默认列表、总数、编辑基线和模板当前版本号忽略已丢弃项，`discarded_only=true` 可单独查询。下一次保存使用全部记录的最大版本号加一。丢弃保持正文、变量、输出契约及内容哈希不变，已冻结的评测可继续完成，费用仍按原任务处理。该版本不能再用于新评测、编译预览、发布或回滚。

## 3. 输出与来源契约

模型输出是提案，JSON Schema Draft 2020-12 校验结构，Pydantic/领域校验负责语义。所有 ref 是 host 生成的短句柄，运行时解析到真实 UUID；不得相信模型生成的 UUID、时间戳、证据编号、URL。anchor_ref 必须属于本次范围，并固定 source_version、publication_version、原文定位；时间由分片/PTS映射，文本采用 Unicode code point 半开区间。引用缺失或错误时拒绝发布关键结论。输出 local_key 可用于同次操作依赖，不可作为数据库键。Markdown 从已验证结构生成，HTML 安全渲染。Schema 中金额/点位用十进制字符串转换 Decimal，禁止非有限数与隐式单位换算。

`transcript-correction` edits 起止针对原稿，不重叠，original 与切片一致；按从右到左应用重放并比较 corrected_text，标点插入可由替换相邻原字符实现；空 edits 时原稿与校对稿相同。数字/代码/日期修改需额外证据或人工审核。原始 ASR/OCR 永远不可被校对覆盖。广告/闲聊以标签过滤，保留原文。对高风险词不确定时保持原词并输出候选。

报告/answer sections 使用 kind 区分 creator_statement/verified_fact/ai_analysis/uncertainty；原话或归因至少一个 anchor，已核验事实至少一个适用 evidence 或能追溯的已核验本地资产，AI 推断必须明确并引用依据，缺失说明不能伪装事实。brief 同样遵循引用规则。最终 UI 引用编号由程序渲染，不接受模型自造编号。

## 4. 模板输入关键约定

- segments：`segment_ref, raw_text, anchor_refs`；new_segments/ordered_segments 增加 part/sequence、真实 start/end、precision 和状态；current_entries 为已存在的 entry_ref/heading/summary/anchor_refs/state；watermark 为连续处理位置与 missing ranges。空覆盖仍可生成部分结果。
- claim_ref / claim / verification_mode：host 冻结最小事实版本及原话、范围、单位、时间；mode as_of/retrospective 与 envelope cutoff 对齐。
- content_meta/period/coverage：作品及版本、最早表达时间、发布记录、统计半开区间、snapshot cutoff、已完成/缺失段及未核验计数；禁止用二次发布时间刷新观点。
- content_units/paragraphs/images：原文单元引用、序号和位置；图像包含 image_ref、anchor_refs；OCR 原始页及 finish_reason 另行传入。
- retrieval_results/creator_views/events/intelligence/candidate_events：host 冻结的结构化资产与引用映射；研究问题/计划/计算引用经过模式检查；模型只能使用本次登记的 ref。
- prediction/calculation：冻结预测原始条件和验证规则；计算值、outcome、缺失原因由程序产生，模型只解释，不能反向修改结果。

## 5. 提示词工程 UI 对应

模板树、编辑器、变量面板、实际编译预览、历史样本选择、A/B 测试、版本差异、发布、回滚及评测记录。版本评测保留在「评测与发布」并作为发布依据；单次运行、费用、关联任务和实际发送的提示词统一从任务详情的调用记录查看。每次模型请求在发送前冻结实际消息与摘要，展开后区分为系统指令、样本输入、上次模型输出、工具结果和修复要求；历史未保存记录不伪造。模型原始内部 reasoning 不作为用户可见日志；实际工具名、参数、结果摘要及证据可展示。敏感值统一脱敏；草稿测试数据使用独立测试 run，禁止写入当前文档指针。质量门槛参见 `evaluation.md`。


## 6. 现有场景提前纳管（M3-00）

用户于 2026-12-21 确认优先纳管已有 AI 场景。所有新增使用提示词的场景均应通过 manifest 注册任务模板、模型角色、输入变量、输出契约和接入状态，并统一通过 Prompt Compiler 加载已发布版本。当前工作区按 PromptsPage 的业务模板目录展示 PT-025、PT-026、PT-003、PT-010、PT-027。PT-001、PT-002、PT-020 仅登记为离线接入，停用的 PT-004 保留历史兼容。业务目录不列出其余规划模板和公共规则。接入状态描述代码支持程度，实时供应商是否启用仍由配置、授权和预算决定。

M3-00 复用数据库已有版本，允许新增带基线和修改说明的独立审阅草稿。草稿保存以最新版本为并发基线，重复请求通过幂等回执返回相同版本。模型角色和输出 Schema 仍使用已登记契约，页面展示其实际内容。任务模板编译预览使用用户提供的样本 payload 和当前公共层，只验证编译及 envelope 约束，不调用供应商或发布结果。正式样本质量评测、独立测试运行、发布、回滚、运行日志和 A/B 留在 M3-01，发布前须满足本章既定验收门槛。


## 7. 随业务模块同步接入

用户确认后续实施到对应模块时同步接入提示词工程。每个使用提示词的 AI 场景由其业务任务负责接入，任务开始时对照 backlog 的 `prompt_integration` 及已登记 PT 模板；若现有输入输出契约满足，复用该模板，否则按版本化流程登记新模板。

模块验收包括 manifest 和提示词菜单显示对应实际接入状态，实际调用通过统一 Prompt Compiler 获取冻结的发布版本，任务或运行记录可追溯版本、模型和 Schema，离线样本通过必填变量、输出校验及相应领域回归。保留业务数据与可信指令分离、宿主安全约束、预算及授权门禁。涉及真实模型或正式发布的验收仍按原 POC 及 M3-01 门槛执行；业务任务无需等待完整 A/B IDE 才接入。


## 8. 样本评测与正式版本生命周期

M3-01 优先实现现有场景的独立测试任务、版本发布、回滚与执行日志。离线回放记录用户提供的同样本两份模型输出及模型说明，只有样本版本存在、候选编译和结构、语义校验通过并获得人工确认，才具备离线模块发布证据；回放验证不代表真实模型质量评测。真实试用 PT-025、PT-026 则从历史成功运行冻结并精确重建样本，沿既有授权场次和 Flash 路由执行基线及候选两次独立调用，试用场景发布必须具备这类通过校验的真实证据。其他规划场景暂以离线回放准备评测，实际模型能力随相应模块接入。

测试历史与执行记录独立于正式结果。发布前核验候选、基线、公共层版本哈希及测试结果；人工评审说明和幂等回执记录在审计。回滚生成新版本，既有历史版本与运行引用保留。公共层涉及全部已接入场景，须逐一评测。原 M2-05、AT-011、AI-14 正式验收保持。
