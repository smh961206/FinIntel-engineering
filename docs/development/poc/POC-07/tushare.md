# POC-07 第 5 步 · Tushare 独立抽样

2026-12-17 上海时间 16:53。用户授权现有权限内 7 次只读查询，新增支出上限 0 元。7 次请求均返回 HTTP 200 和业务码 0，未购买、续费、重试或跨源比对。按[积分规则](https://tushare.pro/document/1?doc_id=108)使用现有权限，无新增订阅，未查询账单。未改动正式默认供应商。Token 文件已由 0644 收紧为 0600，未保存截图、Token、响应原文或实际行情值。

## 真实结果

| 接口 | 样本及结果 |
| --- | --- |
| daily | 000001.SZ，2025-12-01 至 05，5 个交易日均有数值，开收盘价位于当日高低价之间 |
| adj_factor | 同一股票 5 个交易日复权因子均为正数，未计算完整复权序列 |
| index_daily | 000300.SH，同期 5 个交易日齐全，量额为数字，开收盘价在高低价范围内 |
| income | 000001.SZ，2024 年合并年报 1 行，营业总收入为数字 |
| balancesheet | 同一报告期合并报表 1 行，资产总计为数字 |
| cashflow | 同一报告期合并报表 2 行，经营活动现金流量净额均为数字，版本未判定 |
| margin | 2025-12-05 上交所汇总 1 行，融资余额、融资买入额和两融余额均为数字 |

按[日线](https://tushare.pro/document/2?doc_id=27)、[指数日线](https://tushare.pro/document/2?doc_id=95)和[两融汇总](https://tushare.pro/document/2?doc_id=58)文档，日线量、额分别以手和千元计，两融金额为元。本次只验证字段与基础范围，未验证换算及预测。

[利润表](https://tushare.pro/document/2?doc_id=33)、[资产负债表](https://tushare.pro/document/2?doc_id=36)、[现金流量表](https://tushare.pro/document/2?doc_id=44)均限定报告期末 2024-12-31 和 report_type=1。每一行 ann_date 与 f_ann_date 均为合法日期且行内一致，实际公告日期在 2025 年内。日期不能证明日内发布时间。现金流两行未记录逐行值、修订标记或行间日期差异，无法判定是否重复、重述或更新。不得依赖返回顺序选取、合并或累加两行。历史版本唯一性未验证。

## 权限边界与证据

积分截图显示满足 2000 积分档。按[独立权限表](https://tushare.pro/document/1?doc_id=290)，未确认 A 股实时日线和公告权限；[ETF 份额](https://tushare.pro/document/2?doc_id=408)需 8000 积分。这三项均未请求，不能记为接口拒绝测试通过。港美股未调用，按 ADR-046 仍由长桥负责。

- 历史执行命令 `backend/.venv/bin/python poc/POC-07/tushare_probe.py --approved-20261217-free-seven` 退出 0。仅使用官方域名 HTTPS，间隔至少 2 秒，发送前逐项登记。[脱敏回执](tushare-20261217.jsonl)包含结构检查结果。授权已用完，禁止重复发送。
- 仓库根目录执行 `backend/.venv/bin/ruff check poc/POC-07`、`backend/.venv/bin/ruff format --check poc/POC-07`，backend 目录执行 `.venv/bin/mypy ../poc/POC-07/*.py`、`.venv/bin/python -m pytest -q ../poc/POC-07 tests/test_ai_*.py`，退出码均为 0，143 项通过。新增 14 项模拟用例与 1 项脱敏回放。
- 不涉及生产配置或数据库迁移。撤回测试脚本时保留防重账本和凭据权限。下一步为长桥独立授权及只读权限检查，未启用交易。POC-07 整体验收仍在进行。
