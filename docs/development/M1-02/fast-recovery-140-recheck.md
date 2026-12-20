# ADR-140 双平台断流预警与热换线复验

2026-12-20，M1-02。用户批准实施 P0/P1，目标是缩短告警至媒体恢复的时间，减少实际录像缺口。以 ADR-139 的线路优先和首末媒体证据为基础，全部保留现有授权、录制 fence、唯一上游及归档门禁。

## 实现

| 环节 | 当前实现 |
|---|---|
| FLV 预警及失新 | 冷启动 8/15 秒，已取得足够样本后按近期到达间隔使用全轨 4～8 秒、单轨 8～15 秒。通常提前约 2 秒查询新鲜官方候选，至少间隔 5 秒，恢复时取消未完成查询。 |
| 正常 EOF | 主动使用既有监控、账号锁和平台并发上限复核。已完成的同场新观测可立即用于换线，仍保留 8 秒有界等待。 |
| 热换线 | 私有出口释放确认窗口 250 毫秒。首轮每个 FLV 候选响应 5 秒、头部 3 秒，继续失败进入已有 22/8 秒兼容预算。失败主机 30 秒内降低组内优先级。 |
| HLS 备用 | 按分片目标时长及近期真实分片到达间隔设定 6～30 秒期限，仍按完整分片刷新进度，失新后优先 FLV。 |
| 诊断 | 记录预取次数、实际首个续录媒体到达时间与单调时钟恢复耗时、本地媒体到达间隔。既有包级缺口证据仍是归档核验依据。 |

## 已取得证据

| 命令 | 结果 |
|---|---|
| `cd backend && .venv/bin/pytest -q tests/test_bili_trial.py tests/test_hls_input.py tests/test_auto_capture.py tests/test_bili_sources.py --deselect=tests/test_bili_trial.py::test_bili_auto_serial_connections` | 276 项通过、1 项取消选择，退出 0。 |
| `PYTEST_ADDOPTS='-k "open_flv_stall or clean_eof or hls_stall or hls_network_interruption or fresh_flv or learned_bili_route"' bash scripts/test_m1_pipeline.sh` | 隔离 PG17 12 项通过、159 项取消选择，13.24 秒，退出 0。包含 B 站/抖音连接保持但媒体失新、旧流仍开时取得新鲜候选、同场独立 LIVE 以及 HLS 恢复。 |
| `cd backend && .venv/bin/pytest -q -m 'not integration' --deselect=tests/test_bili_trial.py::test_bili_auto_serial_connections` | 912 项通过、224 项取消选择，58.27 秒，退出 0。 |
| `cd backend && .venv/bin/pytest -q tests/test_bili_trial.py::test_bili_auto_serial_connections` | 独立本地 Unix 套接字同场排重 1 项通过，退出 0。 |
| `bash scripts/test_m1_pipeline.sh` | 隔离 PG17 全量 171 项通过，186.19 秒，退出 0。 |
| Ruff、mypy（7 个涉及源码） | 静态检查退出 0。 |
| 已暂存代码树独立导出后重复 276 项录制及监控单测 | 276 项通过、1 项取消选择，退出 0。 |
| `python scripts/validate_final_design.py` | 工作目录存在实际运行 `.env`/`secrets`，静态校验按既有规则退出 1。仅本轮暂存树仍有基线 ADR-122/131/132/133 索引不一致。将工作区已在途的文档索引修复复制到无凭证的临时验证树（排除尚未登记的另一项 ADR-141），静态设计校验退出 0，56 个任务无环、195 个验收/POC ID、140 个 ADR。其他规划修改未纳入本轮提交。 |

## 真实验证与部署

实际部署的四类录制保护对象只读门禁在隔离测试前均为空，未使用任何博主豁免。正式服务未由本轮更新。无数据库迁移、公开契约修改、新增依赖及真实平台请求。后续真实开播与自然网络故障需记录最后完整媒体时刻、新鲜候选取得时刻、失效判定、旧连接释放及恢复首个完整媒体，核验真实缺口和错切、限流次数。有效的官方回溯媒体尚待独立研究，未实现断流媒体补录；五路 72 小时仍为正式验收门槛。
