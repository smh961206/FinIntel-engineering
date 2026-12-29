# POC-07 外部搜索与金融数据验证

2026-12-17 · 第 1 步公开调研与方案完成 · [第 2 步离线模拟通过](offline.md) · [第 3 步抽样结束，日汇总已对平](deepseek.md) · [第 4 步已补测，历史时点证据不足](hithink.md) · [第 5 步已抽样 7 项，3 项未测](tushare.md) · [第 6 步两轮抽样结束](longbridge.md) · [第 7 步供应商能力 POC 通过](assessment.md) · [ADR-046](../../../adr/ADR-046.md)

| 步骤 | 内容 | 验证目标 |
| --- | --- | --- |
| 1 | 范围与方案 | 核对四家接口、权限、存储许可、价格、调用上限和样本，形成预算建议 |
| 2 | 离线验证 | 用合成数据验证权限交集、安全、费用、缺失、限流、超时和审计 |
| 3 | DeepSeek Search / Fetch | 搜索、正文、时间与引用，检查转载去重和独立出处，无其他网页通道 |
| 4 | 同花顺 Financial-API | 验证 A 股快照、日 K、复权、指数、财务报表和个股公告，记录单位及覆盖缺口 |
| 5 | Tushare | 独立验证行情、复权、财务报表、公司公告、ETF 份额、两融及积分要求 |
| 6 | Longbridge | 港美股行情权限、时区、延迟及费用，港美股财报与监管披露的历史覆盖、发布时间、单位、修订和原文链接 |
| 7 | 综合验收 | 对照 AI-07 权限与注入、AI-08 时点与冲突、AI-09 Decimal 与预测、AT-022 无权限，提交证据和成本报告 |

第 4、5 步是互斥配置下的独立测试，按获准来源分别开展。必须且只能启用一家，默认同花顺，可切换至 Tushare，不要求同时持有两家账号，不互相交叉验证。供应商范围同样约束正式产品。M3-03 须在本 POC 验收后实施正式适配器，覆盖联网问答、深度研究和事实核验。不得将模拟测试作为真实接入证据。

## A 股公告验证

- 同花顺按[公告接口](https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/news/news-notice.md)核对列表和详情。区分详情页、解读摘要与原文。验证能否取得原始文件及精确发布时间，不用分页游标推断发布时间。
- Tushare 按[上市公司全量公告](https://tushare.pro/document/2?doc_id=176)验证 anns_d 独立权限、PDF 链接及 rec_time。时间为缺失占位时只保留日期。
- 两家分别测试，禁止交叉补缺。仅有日期时不能认定公告在当天某次发言前已发布。

## 长桥验证设计

第 6 步对港股、美股分别取样，逐市场验证 financial-reports 的三张财务报表与 filings 的监管文件列表。检查标的、报告期、币种、单位、披露时间及原文链接，不能用报告期末代替披露日。无历史修订依据时不得推断当时已知数据。缺少权限或字段时标记不足，不直接请求 SEC EDGAR。保留官方链接不代表已读取原文。

## 同花顺验证设计

依据[官方仓库](https://github.com/Hithink-Tech-Org/Financial-API)的公开说明，建议优先评估只读 REST API，通过独立适配器接入。2026-12-17 验证时使用本地凭据文件。2026-12-29 起，四个探针统一[只读获取管理中心的已发布凭据](../../M1-06/provider-migration-20261229.md)，不再使用原文件。未安装 SDK，未复用上游代码。代码许可不能代替数据使用授权。

- get_stock_quote 和 get_index_history 分别抽取一只 A 股和一个指数，核对一个完整交易日的收盘价、成交量单位、时区和复权方式。
- get_financial_report 选同一公司同一报告期核对收入、币种、单位和首次披露时间。无法证明当时已公开时，不用于历史核验。
- 基金净值不能代替 ETF 份额。ETF 份额和两融覆盖待查。公告列表不等同于原文。港美股行情不列入同花顺验证。
- 按当前来源的接口契约核对单位、复权、版本和时点。缺少权限或证据明确返回缺失，不填零、不自动切换。

## 已执行的离线检查

| 命令（仓库根目录执行） | 退出码 | 结果 |
| --- | --- | --- |
| `backend/.venv/bin/python scripts/validate_ai_contracts.py` | 0 | 32 个 Schema、24 个模板、14 个工具，语义样本仅校验结构 |
| `cd backend && .venv/bin/python -m pytest -q tests/test_ai_tools.py tests/test_ai_strict_validation.py` | 0 | 15 项通过，含搜索参数正反例 |
| `cd backend && .venv/bin/ruff check tests/test_ai_tools.py` | 0 | 通过 |

第 1 步的[权限及预算清单](scope.md)已整理。真实调用须先确认供应商、样本范围和预算。本次离线检查不覆盖真实服务，四项验收均待完成。

## 正式路由约束回归

2026-12-17，在 backend 目录执行以下检查，退出码均为 0。

- `.venv/bin/python -m pytest -q tests/test_ai_*.py`，28 项通过。模拟适配器验证拒绝其他网页供应商、拒绝名称冒用、同花顺三个数据集显式选路、版本缺失不回退。
- `.venv/bin/ruff check src/finintel/ai/providers.py tests/test_ai_providers.py tests/test_ai_tools.py`、同一文件集的 `.venv/bin/ruff format --check` 和 `.venv/bin/mypy` 均通过。

未部署正式服务，未验证供应商接口、账号权限、字段映射和账单。M3-03 保持未开始。回滚路由代码须同步回滚相应调用方并停用外部通道，保留 ADR-046 的供应商限制。

## A 股来源互斥回归

2026-12-17，配置与切换规则见 [ADR-046](../../../adr/ADR-046.md)。在 backend 执行下列检查，退出码均为 0。

- `.venv/bin/python -m pytest -q tests/test_ai_*.py`，37 项通过。覆盖默认同花顺、两种单选、拒绝关闭、空值、多选及非法值、旧配置缺项、注册表选择固定、长桥不受影响。
- `.venv/bin/ruff check src/finintel/ai/{providers,resources}.py tests/test_ai_providers.py` 及同一文件集的 `.venv/bin/mypy` 通过。

当前仅实现文件配置与注册约束，设置页控件、真实供应商调用及切换时的任务处理待正式集成。无数据库迁移。

## 取消独立 EDGAR 接入的回归记录

2026-12-17，以下命令退出码均为 0。

- 仓库根目录执行 `backend/.venv/bin/python scripts/validate_ai_contracts.py`，32 个 Schema、24 个模板、14 个工具通过结构校验。
- backend 目录执行 `.venv/bin/python -m pytest -q tests/test_ai_*.py`，41 项通过，覆盖拒绝注册原供应商及保留长桥路由。
- backend 目录执行 `.venv/bin/ruff check src/finintel/ai/providers.py tests/test_ai_providers.py` 及同一文件集的 `.venv/bin/mypy`，均通过。

未调用真实接口，长桥字段缺失处理及历史覆盖待验证。无数据库迁移，回滚时不得恢复已取消的供应商授权。

## 三地行情、财报及公告范围确认

2026-12-17，仓库根目录执行 `backend/.venv/bin/python scripts/validate_ai_contracts.py`，backend 目录执行 `.venv/bin/ruff check src/finintel/ai/providers.py tests/test_ai_providers.py`、`.venv/bin/mypy src/finintel/ai/providers.py tests/test_ai_providers.py`、`.venv/bin/python -m pytest -q tests/test_ai_*.py`，退出码均为 0。42 项单元测试通过，新增同花顺 filings 模拟路由用例。真实授权、接口覆盖和时点精度待验证。无数据库迁移，回滚须同步恢复工具说明与数据集限制。权限及预算清单见第 1 步记录。

## 第 1 步交付记录

2026-12-17，[公开资料、权限清单与抽样预算](scope.md)已完成。以下命令在仓库根目录执行，退出码均为 0。

| 命令 | 结果 |
| --- | --- |
| `backend/.venv/bin/python poc/POC-07/budget.py` | 默认方案 26 次、备选 28 次，各自新增费用上限 0.04 元，金融接口须确认零新增费用 |
| `backend/.venv/bin/python -m pytest -q poc/POC-07/test_budget.py` | 6 项通过，覆盖两套方案与非法选择 |
| `backend/.venv/bin/ruff check poc/POC-07`、`backend/.venv/bin/ruff format --check poc/POC-07` | 通过 |
| `backend/.venv/bin/mypy --strict poc/POC-07/*.py` | 2 个文件通过 |

无数据库或正式运行配置变更，回滚只需撤回本轮预算脚本、测试与文档记录。未验证实际账号费率、用量、许可和返回值。第 2 步的离线结果见[验证报告](offline.md)。第 3 步仅授权本轮抽样，第 4 步免费授权已用完，第 5 步的 7 次授权已用完，第 6 步两轮共 14 次授权已用完。各轮验收以[最终综合报告](assessment.md)为准。
