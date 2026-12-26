# Tool Registry & Financial Verification V0.4

> 工具权限检查见[执行器](../../backend/src/finintel/ai/tools.py)。外部服务登记及凭据管理与实际查询分开验收。下文的事实核验、预测和研究分别按 M3-03、M3-04、M4-02 实施，供应商能力不得超出 [POC-07](../development/poc/POC-07/assessment.md) 及实际授权范围。

`config/ai/tools.yaml` 为14个逻辑工具的注册表；每个参数均有独立 JSON Schema，返回 `tool-result` envelope，具体 data DTO 由 adapter 校验（本轮尚未实现 SDK 或所有供应商响应 DTO）。工具名称不等于供应商原生方法。用户/模型不能提交任意 URL、SQL、Python、HTTP headers、token 或账户交易操作。

## 1. 工具执行与权限

每次模型调用的有效白名单 = 模式政策 ∩ 任务模板许可 ∩ 用户配置 ∩ provider 能力/授权 ∩ 预算；缺一不可。PT-008/023 规划阶段只提供 planning_tools 的定义，不执行调用；工作流 executor 按同一权限交集及 schema 执行计划，所有依赖验证无环，未完成依赖不得运行。核验 pipeline 的专用 policy 只允许核验所需只读工具；PT-009 不再自行发起搜索。知识库模式仅本地（云模型生成仍可能发送获准上下文）；联网模式本地+web；深研本地+web+financial。模式固定于消息/研究运行，不自动提升。resolve_security 默认本地，不暗中联网；calculate 为注册确定性操作，不是代码执行工具。

流程：解析严格 JSON（拒重复键、非有限数、额外字段）→ 注册/版本/模式校验 → scope ref 解析 → 日期/数据类型/行数/调用额度/超时 → 预算预留 → 执行 → 规范化 → 冻结证据和脱敏审计 → 返回有限内容。工具调用链中网页与结果都是不可信数据，不能扩大权限。只向模型返回需要的证据片段；完整合法保存范围由供应商许可决定；不把原始 API Key、Cookie、授权头、签名链接、原始私密路径传入模型。fetch_webpage 只接收已登记 source_ref，受控解析公网页面，重定向每跳检查、阻止私有/回环/link-local/metadata 地址及 DNS 重绑定；限制正文大小/协议/超时。供应商 fetch 也只传允许的公开链接。调用失败 status 明确，禁止数据为0替代错误。

## 2. 路由与数据契约

[ADR-046](../adr/ADR-046.md) 适用于正式产品和 POC。网页工具仅允许 deepseek，禁止直连回退。金融供应商由执行器按授权显式指定供应商和版本，不接受模型传入路由。正式接入同花顺 Financial-API 的供应商标识为 hithink，首批数据集为 quote（A 股）、index、financial_report 和 filings。A 股数据仅允许当前 a_share_provider 单选来源，必须启用同花顺（默认）或 Tushare 其中一家。未授权或缺字段时不调用另一家，不交叉验证或自动切换。

| 工具 | 首选路由 | 关键口径 |
|---|---|---|
| search_knowledge/get_transcript/get_creator_views | PostgreSQL | 冻结版本/anchor/博主及日期范围 |
| resolve_security | 本地实体词库 | 市场、证券代码、历史别名、有效期 |
| search_web | 仅 DeepSeek Search（auto 也仅指 DeepSeek）；冲突时核对独立原始出处 | 独立来源、网页发布时间、来源URL |
| fetch_webpage | 仅 DeepSeek Fetch | 原文/摘要区别、发布日期、正文快照 |
| get_stock_quote | Longbridge 权限范围；A 股按单选配置 | 交易所时区、延迟/实时、复权、币种 |
| get_index_history | A 股按单选配置，核对指数口径 | 交易日、指数类型、OHLC、口径 |
| get_etf_shares | A 股按单选配置，覆盖待验证 | 份额单位、净值日期、数据覆盖 |
| get_margin_data | A 股按单选配置，覆盖待验证 | 融资余额/买入额/两融余额独立 |
| get_financial_report | A 股按单选配置；港美股仅 Longbridge financial-reports | 财年/季、公告日、币种、单位、修订可用性 |
| get_company_filings | A 股按单选配置；港美股仅 Longbridge filings | 公告 ID、发布日期及时间精度、详情页或原文链接，不推定受理时间 |
| get_economic_data | FRED/BLS/BEA/央行/统计局等注册系列 | period、发布日期、vintage、季调 |
| calculate | Python Decimal / NumPy/pandas 受限函数 | 公式、精度、输入快照、方法版本 |

工具 result.data 建议 canonical DTO：本地检索 items[{version_ref,anchor_refs,text,score,metadata}]；搜索 results[{source_ref,title,url,snippet,published_at}]；抓取 page{source_ref,body,content_hash,published_at,retrieved_at}；专业数据 dataset{dataset_ref,metric,entity_refs,rows,units,coverage,timezone,calendar,adjustment,data_as_of,published_at,retrieved_at,source_ref,revision}; 计算 result{calculation_ref,operation,method_version,input_refs,formula,value,unit,coverage,limitations}；所有时间可空且缺失需明确，数字按十进制字符串。dataset.rows 的列定义按注册数据集版本冻结，不假设通用字段；保存原始合法数据或内容哈希、必要最小证据、查询参数和返回缺失。工具 data 是 adapter DTO 而不是模型自由输入；下一轮 API/实现补齐类型化 SDK 和 provider 合约测试。

Longbridge OpenAPI 行情权限与 App/网页权限不等价；仅使用只读行情、财报与披露接口，禁止交易权限。Tushare 各接口积分/限频独立。长桥未提供的数据明确标记缺失，不回退到独立监管接口。宏观历史 as_of 需要 vintage 或可证实当时公开的版本，无时点数据返回不足，不用当前修订值冒充历史。DeepSeek 的结果存储与引用受许可限制。没有账号或权限时返回 denied/partial，不自动切换为未经许可的数据源。

长桥接口资料：[财务报告](https://open.longbridge.com/zh-CN/docs/api/financial_report)、[标的监管文件](https://open.longbridge.com/zh-CN/docs/api/list_filings)。

资料（2026-12-13 核对）：https://open.longbridge.com/docs ; https://open.longbridge.com/pricing ; https://tushare.pro/document/2?doc_id=290 ; https://api-docs.deepseek.com/zh-cn/guides/search/ 。

## 3. 核验闭环

Claim 冻结 statement、原始 anchor、实体、时间、数值、单位、scope。实时 S/A 优先；其他在内容结束后统一执行，主观观点与未来预测进入独立流程。PT-008 规划→executor 按权限执行→证据快照→PT-009 结论→程序校验→不可变 VerificationVersion 及关联证据。先查已有同口径证据与缓存（校验时效、许可、时点、scope、配置），重大新闻/冲突才增加独立搜索与官方原文。证据级别 L1 官方披露、L2 专业金融数据、L3 可靠媒体/研究、L4 一般网络、L5 传闻；等级不是充分性。转载同源只计一次；搜索摘要仅定位来源，不能单独确认数字。所有结果保留 published_at、data_as_of、retrieved_at、checksum、单位、口径、修订、证据等级；as_of cutoff 严格校验可得时间。未知发布时间不默认通过 as_of。`confirmed / partially_confirmed / contradicted / conflicting / outdated / insufficient / not_verifiable` 分别表达直接支持、部分支持、明确冲突事实、证据互相冲突、时点过期、证据不足、不可核验。confirmed/contradicted 必须有直接证据，不能只凭模型常识；结论人工修改生成版本，不修改博主原话。

## 4. 确定性金融计算

calculate 只支持注册函数，取已冻结 dataset_ref/证据；参数 schema 与领域规则双重验证。percent_change=(end/start-1)*100，baseline=0 或缺失拒算；百分比与百分点不同。ETF 估算净流入=Σ(份额_t−份额_{t−1})×NAV（明确 prior_nav 或 current_nav），不是基金规模变化，也非确切现金流；单位换算、同一份额口径、复权/拆分、交易日、覆盖基金清单、起始前一日份额、缺失天数必需。缺失不补0，不外推全市场。估值分位 population_rank 明确样本区间、并列规则、有效样本数及负 PE 处理，计算方法版本固定。相关性对齐时间/频率、缺失、样本数，不能推导因果。金额 Decimal；统计可用 NumPy/pandas，但保留输入及方法版本、精度、异常。模型只解释程序结果。

预测：冻结预测版本、标的、比较运算、目标、基准（明确/发表时可得最后收盘）、窗口类型（交易日/自然日）、价格口径、条件。条件不可判定或原话歧义，标记 unverifiable；未到期 pending；条件明确未满足 condition_not_met，不计失败。价格触达与期末收盘不同；用真实交易日历及 OHLC/close 规则计算，避免前视偏差。程序生成结果，PT-015 仅解释，若模型建议与程序 outcome 不符则拒绝。命中率分母只包括可验证且已到期、条件满足的唯一预测；披露分母与排除原因，不评判博主总体水平。
