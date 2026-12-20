# ADR-129 连续录制增强独立复验

2026-12-20，M1-02。按用户要求先实现余下增强，再进行真实直播复测。

## 已验证

| 验证 | 实际结果 |
| --- | --- |
| `cd backend && .venv/bin/python -m pytest -q tests --ignore=tests/integration --deselect=tests/test_bili_trial.py::test_bili_auto_serial_connections --tb=short` | 877 passed，1 deselected，退出 0，48.48 秒 |
| `cd backend && .venv/bin/python -m pytest -q tests/test_bili_trial.py::test_bili_auto_serial_connections --tb=short` | 受控单独使用 Unix 套接字，1 passed，退出 0 |
| `.venv/bin/ruff check src/finintel` 与相关新增测试，`ruff format --check` 同范围 | 退出 0，210 个文件已格式化 |
| `.venv/bin/mypy src/finintel/recording src/finintel/auth/hls_media.py src/finintel/auth/bili_media.py src/finintel/entrypoints/auth_collector.py src/finintel/collection/delete_checks.py src/finintel/history.py src/finintel/live_media_cleanup.py` | 47 个源码文件，退出 0 |
| `tests/test_online_replay.py` | 100 秒合成 FLV，关闭已发布 MKV/TS 前缀后终止 FFmpeg，后续原始输入继续到达。直播中重新派生并发布 90 秒以后的直播 TS，终局录像 ≥99 秒。原始输入字节、此前公开 MKV/TS 摘要一致 |
| `PYTEST_ADDOPTS='-k deferred_archive' bash scripts/test_m1_pipeline.sh`（实现首次集成验证） | 临时 PG17，1 passed，150 deselected，退出 0。第一轮封存预约释放采集代次，第二轮已收到合成输入且仍录制时登记第一轮，重复封存幂等 |

10:34 左右实际录制保护门禁只读查询：活动场次 0，可能仍在直播的监控游标 0，未结束录制运行 0，未过期录制租约 0。测试使用合成流、Fake 平台和隔离数据库，未主动开播、修改真实监控或发起真实平台验收。

## 最终全管线及 HLS 验证

- `bash scripts/test_m1_pipeline.sh` 最终临时 PG17 153 项全部通过，133.75 秒，退出 0。前轮 150 项通过、1 项失败，发现合成慢速源中后继 MKV 比可信 TS 批次稍晚打开，补齐不依赖新 TS 的闭合 MKV 前缀发布及已关闭进程的最后核验后复验通过。
- 独立重复全量临时 PG17 管线 `bash scripts/test_m1_pipeline.sh`：153 passed，123.50 秒，退出 0，包含封存后台的逐包与双轨完整解码核验。
- 临时 PG17 定向六项全部通过（B 站、抖音 × HLS TS、fMP4，以及两平台常态 FLV 中断后同场新运行切 HLS）。实际本地 FFmpeg 归档、完整原始媒体大小、两运行时间区间不重叠和回放索引通过。
- HLS 13 项独立验证全部通过，覆盖无公网连接的假 DNS、截断 HTTP 资源、非法协议/私网/域名/跨来源引用、加密清单、同清单刷新签名后的序号续接、分片重试、时间轴不连续前后两段独立接收。
- 原始分卷、在线重放和恢复的相关定向 41 项通过；最后提交前非集成全量 877 项通过，隔离套接字 1 项独立通过。无平台网络请求或真实账号配置变更。

## 正式部署

- 发布目录 `data/releases/hls129-hxz5ve6q`。分别以实际 auth-egress、API 与 Collector 的 Compose 配置链为准；完整解析差异仅对应目标 `/app/src` 来源。出口更新前及 API/Collector 更新前分别执行实际只读保护门禁，皆为空，未使用申明辉豁免且未打断任何在途录像。额外检查旧运行待封存预约。
- 定向更新 auth-egress `51c510be793c`、API `18aed8c27104`、Collector `a32b55bb5d5a`；七个常驻服务全部健康。两个出口模块与 API/Collector 各二十个新增或修改模块在发布快照和工作区逐字节一致。关键运行模块容器摘要已核实。Web、DB、Worker、Scheduler 无需更新，无数据库迁移。
- 回滚源为 `endfix110-JvyyaP/auth-egress-src` 与 `continuity128-0x481x7q/{api,collector}-src`，回滚前必须重新查保护门禁和待封存预约；完整保留新输入证据，必要时用新版恢复工具复核。
- 10:39:46 新 Collector 的 B 站申明辉 OFFLINE，成功轮询、错误 0，下一轮 10:39:51。抖音按原单平台选择仍未启用。已请用户自然开播 B 站进行全流程复测，当前等待用户开播。

## 边界

- 跨运行异步封存以完整原始输入和可验证的旧运行尾部边界为前提。严重损坏且无法获得可信边界的运行保留旧媒体并进入原有恢复路径。
- 在线派生重启有限次数，容量余量不足时优先保护持续原始输入。真实上游未到达的字节、协议不可用或磁盘耗尽仍可能产生缺口。
- 真实平台 HLS 候选、起中尾 WebUI、自然下播和五路 72 小时尚待专项验收。

## 独立发布后核验

- 发布快照 `hls129-hxz5ve6q`。API `18aed8c27104`、Collector `a32b55bb5d5a`、授权出口 `51c510be793c` 实际挂载该快照，各自为 healthy、重启次数 0。与本地实现逐字节摘要比对通过，分别覆盖 20、20、2 个变更源码。其他四个常驻服务仍健康，未重建。
- 发布后只读查询：活动会话、可能直播中的游标、未结束运行、有有效租约的运行、待独立封存运行均为 0。申明辉 B 站监控开启、OFFLINE，抖音监控保持关闭、OFFLINE。未进行真实直播复测，无迁移。
