# POC-07 第 1 步 · 供应商权限与首轮抽样预算

2026-12-17 核对公开资料，适用 [ADR-046](../../../adr/ADR-046.md)。本文件是验证方案，第 1 步时尚未取得真实调用授权。后续执行见[第 3 步](deepseek.md)和[第 4 步](hithink.md)。报价和权限在实测前重新核对，未查明的价格不按免费处理。

## 首轮建议

默认选同花顺。DeepSeek 直接调用 Search 和 Fetch 各至多 4 次，长桥港股、美股各 5 次，同花顺 8 次，总计至多 26 次。按公开人民币价格，8 次网页请求全部成功为 **0.04 元**。建议本轮新增费用以此为限，金融接口新增支出上限 0 元，只用已有且确认无额外付费的权限。不充值、不买套餐、不启用模型推理、OCR、交易或批量导出。未获准的服务单独标记阻塞。

Tushare 为备选方案。若改选它，A 股上限改为 10 次，合计 28 次。两种方案不叠加，不交叉核验。若后续另行测试 Tushare，须按新的授权范围单独计算，不重复其他市场已取得的证据。

## 公开权限、价格与账号核查

| 服务 | 公开信息及依据 | 真实调用前须核对 |
| --- | --- | --- |
| DeepSeek | [独立搜索和抓取](https://api-docs.deepseek.com/zh-cn/guides/search/)每项每千次成功请求 5 元。Search 账号上限 100 QPS，Fetch 25 QPS，目标域名另有限制。HTTP 200 且搜索有结果或抓取有正文才计费。模型内置工具价格不适用于此次直接调用。 | 开放平台 API Key、人民币计费、余额及当日价格。无免费额度假设，外部响应丢失一律先对账。 |
| 同花顺 | [官方服务范围](https://github.com/Hithink-Tech-Org/Financial-API)及 [REST 说明](https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/README.md)区分公开与客户端专用接口。查阅资料未确认通用免费额度、单价及固定频次。 | 账户 API Key、可用接口、日余量、速率、历史区间及收费方式。仅用公开 REST，权限未知先停。只记录错误分类，不因业务限流码 4001 自动重发。 |
| Tushare | [权限价目表](https://tushare.pro/document/1?doc_id=290)中 120 积分档 0 元，限非复权日线，50 次/分、每日 8000 次。2000 档 200 元/年、200 次/分，5000 档 500 元/年、500 次/分。实时日线另列 200 元/月、50 次/分；公告另列 1000 元/年、500 次/分。 | Pro Token、当前积分、独立权限及到期日。[三表、两融汇总](https://tushare.pro/document/1?doc_id=108)及[指数日线](https://tushare.pro/document/1?doc_id=95)从 2000 积分起，[ETF 份额](https://tushare.pro/document/2?doc_id=408)需 8000 积分。积分是准入门槛，不能替代独立权限。 |
| 长桥 | [定价页](https://open.longbridge.com/zh-CN/pricing)列基本面和资讯为免费，美股 LV1 免费、港股 LV1 为推广免费。OpenAPI 权限与客户端独立。[行情问答](https://open.longbridge.com/zh-CN/docs/qa/broker)给出每秒 10 次、并发 5，实际按账户及具体接口较低限制执行。 | OpenAPI App Key、App Secret、Access Token 的本地引用、账户地区、两市行情等级、实时或延迟标识、财报和公告权限。不购买 LV2。 |

凭据由本地 secret file 提供，不在聊天、配置、报告或测试样本中提交真实值。账号核查只需脱敏后的权限名称、额度、价格和有效期。以上订阅价不计入本轮，不建议为测试预购。

## 样本与判断标准

所有标的仅为公开测试样本。历史日线选 2025-12-01 至 2025-12-05，正常休市按交易所日历处理。财报取截至 2025-12-31 已公开的最近完整财年，另查长桥对应市场中报或季报。最新快照及新公告按实际查询时间独立记录，不用作历史证据。

1. **DeepSeek**。搜索“中国人民银行 2025 年第三季度货币政策执行报告”“国家统计局 2025 年 11 月 CPI”“香港交易所 2025 年交易日历”“Apple fiscal 2025 results”。每题最多抓取一条已登记且获准的公开官方 HTML 来源。核对 URL、标题、发布日期、正文与摘要差异、同源转载。无合适来源跳过，不能改成直连。
2. **同花顺**。以 300033.SZ 为样本，查快照、历史日 K、利润表、资产负债表、现金流量表、公告列表、首条公告详情各一次，另查沪深 300 指数日线一次。按官方代码表预核标识，无法确认就跳过。[公告接口](https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/news/news-notice.md)中的 time 用于分页，不能作为精确发布时间。记录 date 的精度、pc_url 的链接类型及是否存在原文。公告解读不作原文依据。
3. **Tushare（独立备选）**。000001.SZ 的 rt_k、daily、adj_factor、income、balancesheet、cashflow、[anns_d](https://tushare.pro/document/2?doc_id=176) 各一次。000300.SH 的 index_daily、510300.SH 的 etf_share_size、上交所单日 margin 各一次。请求 rec_time，缺失或零点占位只认日期。区分总份额、净值、融资余额和两融余额，核对万份到份的换算。
4. **长桥**。700.HK 与 AAPL.US 分别查报价、历史日线、[年度三表和另一报告期三表](https://open.longbridge.com/zh-CN/docs/api/financial_report)、[披露列表](https://open.longbridge.com/zh-CN/docs/api/list_filings)。每市场每项一次，三表合并请求。分别记录币种、单位、财年、发布时间、可追溯的修订标识和原文件地址可用性。缺失即注明，不能将最新修订值当作历史值。只检查链接字段，不下载文件或调用 EDGAR。

## 保存、引用与安全边界

- [DeepSeek 服务协议](https://cdn.deepseek.com/policies/zh-CN/deepseek-open-platform-terms-of-service.html)不能代替原网站的内容许可。仅用公开问题，不送入用户逐字稿或金融供应商原始数据。
- 同花顺仓库的 MIT 许可不作为行情或公告再分发授权。核查账号数据条款后分别决定缓存、摘要和证据保留范围。
- [Tushare 服务协议](https://tushare.pro/document/1?doc_id=405)及[用户协议](https://tushare.pro/document/1?doc_id=409)须结合订阅权益核查。按个人研究场景评估，不共享 Token，不向第三方转送数据。
- [长桥香港平台协议附件一](https://longbridge.com/hk/zh-CN/support/topics/usmarket/user-agreement)对个人行情用途、复制和分发有限制，不能据此确认其他地区或 OpenAPI 的全量落盘权。按开户地区和具体数据协议核对。
- 未确认持久化权限时只保留脱敏的执行记录（接口名、时间、请求数、状态、缺失字段、费用），不落盘响应正文、PDF、行情行值或签名链接。仅在许可范围内增加来源引用、内容哈希和必要字段。不能满足证据复核时标记证据不足。禁止把供应商数据发给云模型，直至该用途得到明确许可。

## 执行与验收

按获准来源逐一执行，串行且请求间隔至少 2 秒，若供应商限制更严则从严。每个业务请求发送前计数并预留费用，失败也占用次数。禁止自动重试和翻页。额外认证、解析或 SDK 隐式请求须先核清，超出计划不发。未授权、余额不足、未知价格、权限不足、限流、计费不明或到达上限时停止相关调用并记录原因。凭据失效不能更换供应商继续执行。

保留每个样本的执行状态、证据精度、数据截止时间、发布时间、查询时间及费用对账状态。AI-07 查权限和注入防护，AI-08 查发表时可用性与冲突，AI-09 查 Decimal、单位和预测边界，AT-022 查无权限时不填零。一次抽样不能证明全历史覆盖。真实抽样状态见执行计划，四项均未完成正式验收。

离线复算命令为 `backend/.venv/bin/python poc/POC-07/budget.py`。脚本只计算两套建议上限，不执行联网、不提供运行时预算保护。
