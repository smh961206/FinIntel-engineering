# POC-07 第 6 步 · 长桥港美股只读抽样

2026-12-17。依据 ADR-046，港股和美股由 Longbridge 查询。两轮授权共 14 次已用完，报价、日线、三表和公告列表均取得样本，历史时点证据不足。

## 查询范围

每个市场各选五项，标的固定为 700.HK 和 AAPL.US。仅使用 [OpenAPI 免费及已有权限](https://open.longbridge.com/zh-CN/pricing)，新增费用上限 0 元，不购买行情，不查询交易或账户数据，不下载公告，不请求 SEC EDGAR。

| 接口 | 计划与核验项 |
| --- | --- |
| [实时报价](https://open.longbridge.com/zh-CN/docs/api/list_quotes) | 各一次，证券代码、价格、成交时间和是否有延迟标识；非交易时段不能证明实时性 |
| [历史日线](https://open.longbridge.com/zh-CN/docs/api/list_history_candlesticks) | 各一次，市场当地 2025-12-01 至 05，不复权，检查五个交易日和开高低收量 |
| [财务报告](https://open.longbridge.com/zh-CN/docs/api/financial_report) | 各两次，年度三表及港股中报或美股第三季度三表。逐表检查币种、科目数值、报告期、披露时点及修订标记。报告期不能证明首次披露日 |
| [监管披露](https://open.longbridge.com/zh-CN/docs/api/list_filings) | 各一次，检查标题、公告编号、发布时间及 HTTPS 文件链接覆盖。存在链接不代表已读原文 |

只向 openapi.longbridge.com 的四个只读路径发送签名请求，报价和日线按官方协议为 POST。每次先登记，串行间隔至少 2 秒，禁用重定向、自动重试和翻页。非成功 HTTP 或业务码、超时及响应异常停发，账本防止重复运行。不保存供应商报表、价格、公告内容、链接、签名或凭据。

## 离线准备记录

单文件 longbridge.key 支持按 App Key、App Secret、Access Token 顺序每行一个值或具名配置；也兼容分别保存的三个文件。实际单文件权限已从 0644 收紧到 0600，Git 忽略，格式可解析。未据此确认凭据有效。

仓库根目录执行 `backend/.venv/bin/ruff check poc/POC-07` 和 `backend/.venv/bin/ruff format --check poc/POC-07`，backend 目录执行 `.venv/bin/mypy ../poc/POC-07/*.py` 及 `.venv/bin/python -m pytest -q ../poc/POC-07 tests/test_ai_*.py`，均退出 0，154 项通过。含 11 项长桥离线测试，覆盖 OpenSSL 合成签名样本、只读范围、停发和防重等。无生产配置或数据库迁移。回滚可撤回本轮脚本及测试，保留凭据访问限制与已产生的防重账本。

## 两轮真实查询

上海时间 17:01 至 17:02 的[首轮 10 次](longbridge-20261217.jsonl)和 17:06 的[补测 4 次](longbridge-reports-20261217.jsonl)均返回 HTTP 200、业务码 0。按已有权限新增支出 0 元，未核对独立账单。未下载文件或调用交易接口。

- 两只股票分别取得一条代码匹配、有数字价格和时间戳的报价。未见所查延迟标记，不能确认实时性。未复权日线各有五条，市场当地日期和开高低收量检查通过。
- 两个市场各取得 50 条公告，标题、编号、发布时间和 HTTPS 文件链接各覆盖 50 条。未校验正文、文件可访问性及与报表版本的对应关系。
- 首轮按[网页文档](https://open.longbridge.com/zh-CN/docs/api/financial_report)使用 `kind=All&period=Annual` 等参数，四组均未解析到三表。首轮退出码仅反映请求完成。补测参考官方 SDK 的[查询逻辑](https://github.com/longbridge/openapi/blob/0b7973d365f1c2b8655e9c9903ba14331f610b2b/rust/src/fundamental/context.rs)及[枚举](https://github.com/longbridge/openapi/blob/0b7973d365f1c2b8655e9c9903ba14331f610b2b/rust/src/fundamental/types.rs)，改用 `kind=ALL` 和下表的 `report`，同时兼容对象和数组。首轮未保留原文，无法隔离两项改动的影响。现探针遇任一表无带期间的数值时最终退出 4。

| 标的及请求 | 有数值的财年 | 币种 | 利润表 | 资产负债表 | 现金流量表 |
| --- | --- | --- | --- | --- | --- |
| 腾讯年报 af | 2016–2025 | HKD | 80/80 | 110/110 | 80/80 |
| 腾讯中报 saf | 2016–2026 | HKD | 88/88 | 121/121 | 88/88 |
| 苹果年报 af | 2016–2026 | USD | 88/88 | 121/121 | 87/88 |
| 苹果三季报 q3 | 2016–2026 | USD | 88/88 | 121/121 | 85/88 |

分子为通过十进制格式检查的值数，分母为值记录数。苹果现金流量表共四项未通过，原因未判定，不补零。报告类型按请求记录，返回期间标签未匹配预设格式，未独立确认季度口径。所查字段未确认单位倍率、首次披露时间和修订版本，不能用最新返回值还原 2025 年末已知事实。

## 执行证据

仓库根目录先后运行 `backend/.venv/bin/python poc/POC-07/longbridge_probe.py --approved-20261217-free-ten` 和 `backend/.venv/bin/python poc/POC-07/longbridge_probe.py --approved-20261217-reports-four`，均退出 0。仅作历史记录，不重跑。修正回执测试的导入问题后，按上节离线命令复验，pytest 另加 `--tb=short`，共 157 项通过，含长桥 14 项，Ruff、mypy 和 pytest 均退出 0。
