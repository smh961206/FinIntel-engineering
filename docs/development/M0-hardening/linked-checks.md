# POC-04 与 M1-01 联动验收

2026-12-17，依据 ADR-035、039～041、043、044。仅执行离线和临时库测试，无真实平台、付费请求或生产迁移。以下最终命令退出码均为 0。

## POC-04 · AI-01、FLOW-06、AT-015

- [x] 预算充足时仍拒绝有未知费用的新预留。多笔预留逐笔解除，8 次并发相同回执只入账一次，拒绝金额和请求键冲突。计价失败保留未知费用。
- [x] 子进程写入预留后退出，同工作区新探针在发送前停止。离线对账只归档匹配的凭证，不启动新请求。合成 OCR 测试使用独立临时目录。
- [ ] 百段双轮人工听写、图表复核、校对效果和质量指标仍待完成。第二份日汇总已匹配 176 笔，不能据此认定逐笔 ID 一致。

在 poc/POC-04 运行 `.venv/bin/ruff check finintel_poc04 tests`、`.venv/bin/ruff format --check finintel_poc04 tests`、`.venv/bin/mypy` 和 `.venv/bin/python -m pytest -q`，87 项通过。实现见 finintel_poc04 下 budget.py、models.py、live_probe.py，测试见 test_budget.py 和 test_ocr_guard.py。操作和范围见该目录 README。

## M1-01 · CAP-01、AT-018、UI-035、DB-02、FLOW-06

- [x] `bash scripts/test_m101_db.sh`，临时 PG17 与合成适配器 6 项通过。同一管理会话两次读取、不同幂等键并发授权复用一个扫码 ID，拒绝私网 HTTP 来源。本机注销后管理接口拒绝访问，平台凭据保留，新会话拒绝旧令牌。撤销平台凭据不注销管理会话。使用 ASGI 客户端模拟两个标签页。
- [x] `bash scripts/test_m0_f04.sh`，同一临时 PG17 实例的两个隔离库。首次演练误用 Collector 访问 settings 被拒，修正为应用角色读取安装 UUID、Collector 读取密文。核对博主、平台账号、直播绑定和版本，验证独立备份密钥、拒绝错误密钥和安装标识，恢复后通过合成适配器重新验证并签发租约。未放宽授权。
- [x] 独立临时脚本目录复用工作区后端及部署文件，指定独立 Compose 项目和回环端口 56594，运行 `FININTEL_M004_TARGET=tests/integration/test_runtime_integration.py bash scripts/test_m0_04.sh`，13 项通过。覆盖 WAITING_AUTH 到期后未决调用不重新入队、取消后禁止重跑、明确未发送可重新调度、旧代次写入被拒。此处仅验证任务调度保护。
- [x] backend 中运行 `.venv/bin/pytest -q -m 'not integration'`，95 项通过，43 项未选中。运行 `.venv/bin/ruff check src tests ../scripts/m0_f04_drill.py`、变更文件 Ruff 格式检查和 `.venv/bin/mypy src tests ../scripts/m0_f04_drill.py` 通过。apps/web 中 `pnpm test` 通过 23 项。
- [ ] 真实平台浏览器扫码与过期重登、真实授权状态驱动 WAITING_AUTH 恢复、跨进程回执及完整端到端仍待 M1-01 正式适配器与受控验收。

变更见 backend/src/finintel/runtime/service.py、backend/tests/integration 下 test_runtime_integration.py 和 test_collector_credentials.py、scripts/m0_f04_drill.py。回退前暂停未决任务重跑及真实探针，保留所有原始预留、回执和密钥。下一步可离线推进 M1-01 博主管理 API 契约。
