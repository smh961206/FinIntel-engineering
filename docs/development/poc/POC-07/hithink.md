# POC-07 第 4 步 · 同花顺 Financial-API 实测

2026-12-17 上海时间 16:27:46 至 16:28:02。用户授权 8 次免费查询，本轮已全部使用。8 次均为 HTTPS GET，HTTP 200 且业务码 0。无重试、翻页、跳转、文件下载、交易或跨供应商请求。结果为**接口可达，历史披露时点证据不足**。

## 范围与费用

[同花顺官方仓库贡献者对免费范围的答复](https://github.com/Hithink-Tech-Org/Financial-API/issues/132#issuecomment-7332014591)说明公开数据目前免费，频率及日额度有限。按[公开接口目录](https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/README.md)仅选公开能力，按该口径新增费用 0 元。未购买服务、未核对独立账单，未探测账号剩余额度或限频阈值。已将本地密钥文件权限从 0644 调整为 0600，文件由 Git 忽略。未保存密钥、供应商响应原文、公告内容或行情数值。

## 逐项结论

| 查询 | 本轮实际证据 | 边界 |
| --- | --- | --- |
| 300033.SZ 快照 | 1 行，证券代码匹配，最新价、成交量、时间戳为数字 | 收盘后抽样，不证明盘中实时性 |
| 300033.SZ 股票日线 | 请求前复权，2025-12-01 至 05 共 5 个预期交易日，开高低收、量、额均为数值 | 未比对未复权价格，未独立校验复权因子 |
| 000300.SH 沪深 300 日线 | 同一窗口 5 日齐全，开高低收、量、额为数值 | 未验证其他指数或长期覆盖 |
| 利润表 | 300033.SZ 2024 年报，营业收入 operating_income 可读 | 披露时间未通过 |
| 资产负债表 | 同一报告期，资产总计 assets_total 可读 | 披露时间未通过 |
| 现金流量表 | 同一报告期，经营活动现金流量净额 act_cash_flow_net 可读 | 披露时间未通过 |
| 公告列表 | 首条有序号、标题、日期与详情页链接 | 链接未以 .pdf 结尾，未确认精确发布时间 |
| 公告详情 | 通过首条序号取得详情，序号匹配，标题和解读非空 | 未确认原文直链或精确发布时间，解读不作为原文 |

[财报字段契约](https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/a-share/financials.md)区分报告期末与披露日。三表各返回一行，证券代码、年度、币种 CNY、报告期末均匹配。探针检查 report_date_ms 是否为整数且晚于上海时间 2024-12-31 零点、早于 2026-01-01 零点，三次均为 false。脱敏记录仅保留布尔结果，无法区分字段缺失、类型、单位或范围问题。不能推断实际披露晚于截止日，也不能将这些数据直接用于“当时已知”核验。未验证修订历史。

[公告契约](https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/news/news-notice.md)中的 time 为分页游标。本轮检查列表 date 与 pc_url，详情检查 pdf_url、file_url、original_url，两处均检查 publish_time、publish_at、rec_time。未发现这些精确时间字段有值。仅据此限制本样本，不断言所有公告均缺少这些能力。只有日期时，同日发言前是否已公开应标为证据不足。

## 复核记录

- 仓库根目录运行 `backend/.venv/bin/python poc/POC-07/hithink_probe.py --approved-20261217-free-eight`，退出 0。仅记录历史命令，不复跑。退出码表示本轮请求完成，字段缺口以[脱敏回执](hithink-20261217.jsonl)为准。
- 根目录执行 `backend/.venv/bin/ruff check poc/POC-07` 和 `backend/.venv/bin/ruff format --check poc/POC-07`，backend 目录执行 `.venv/bin/mypy ../poc/POC-07/*.py` 与 `.venv/bin/python -m pytest -q ../poc/POC-07 tests/test_ai_*.py`，均退出 0，122 项测试通过。含 7 项同花顺离线用例及 1 项脱敏回放。未将离线用例计为真实调用。
- 无数据库迁移或正式路由变更。回滚本轮脚本时保留本地防重记录及密钥权限。POC-07 维持 in_progress，下一步可准备 Tushare 独立验证。未授权其他来源。若后续单独授权补测披露时点，应分别记录字段存在性、类型及日期边界判断，不保留完整报表。

## 第 4 步补测 · 财报披露时间与公告原文

2026-12-17 上海时间 16:42:32 至 16:42:42。承接用户继续免费补测的指示，独立限定 5 次公开 GET。原 8 笔账本保持不变。三张年报各一次、同一股票公告列表一页 20 条、首条详情一次。5 次 HTTP 200 且业务码 0，两轮共 13 次。按公开免费范围新增费用 0 元，未核对独立账单。未发起其他供应商请求或下载原文。

### 2024 年度财报

300033.SZ 的利润表、资产负债表和现金流量表均返回 2024-12-31 期末。三表 report_date_ms 均存在，均为 13 位整数，换算为上海时间零点，距期末 434 天，即 2026-03-10。三项均晚于 2025-12-31 的核验截止日。这解释了补测中同一校验失败的原因，首轮未记录原值，无法证明两次返回值完全相同。

[财报文档](https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/a-share/financials.md)将该字段定义为披露日，但此样本无法证明它是首次披露日，也无法确认是否为后续版本的日期。没有独立版本证据前，不得用这批数值验证截止日之前的陈述，也不得把本地零点当作实际发布时间。该结论只适用于本次样本。

### 公告

[公告接口](https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/news/news-notice.md)列表中 20 条均有日期、分页游标和 HTML 详情页地址。首条公告详情的序号匹配，存在解读信息。列表和该详情均未检出 PDF 引用或可确认的精确发布时间。嵌套的 content 不能据字段名认定是公告原文。未访问 pc_url，不能判断页面是否另有原始文件。保留日期粒度，同日先后未证实，不从 time 游标推断。不得据此认定所有公告都没有 PDF。

### 证据和回滚

- [补测脱敏回执](hithink-disclosure-20261217.jsonl)。仓库根目录执行 `backend/.venv/bin/python poc/POC-07/hithink_probe.py --approved-20261217-disclosure-five`，退出 0，仅记录历史命令，不重复执行。
- 根目录执行 `backend/.venv/bin/ruff check poc/POC-07`、`backend/.venv/bin/ruff format --check poc/POC-07`，backend 目录执行 `.venv/bin/mypy ../poc/POC-07/*.py` 和 `.venv/bin/python -m pytest -q ../poc/POC-07 tests/test_ai_*.py`，均退出 0，128 项通过。新增时间边界、限次脱敏及真实回执离线复核。
- 未改生产路由或数据库。回滚时保留两份防重账本。下一步为第 5 步独立核查 Tushare 权限，无交叉验证或自动切换。未获得 Tushare 调用授权。
