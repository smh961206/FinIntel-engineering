# ADR-136 双平台 FLV 首选、HLS 失新回退及真实尾片修复

任务 M1-02，用户 2026-12-20 明确要求两平台均首选 FLV。真实依据见[本轮抖音](douyin-long-live-20261220-1405.md)。对照本机 DouyinLiveRecorder `main.py:select_source_url` 的抖音 FLV 首选及 H.265 回退策略，本轮保持 FinIntel 当前 AVC 媒体契约。

## 变更与验收

- `automatic.py`、`bili_trial.py`、`bili_sources.py`，新连接始终 FLV 优先，HLS 偏好不再跨运行黏连；抖音官方 reflow/监控响应 FLV 耗尽时先刷新 enter 的 FLV，B 站先官方主 FLV 及按需备用 FLV。HLS 完整媒体失新后及时结束本输入，优先发起新的 FLV 选择；同清单序号普通 HTTP 故障续接保留。记录实际 FLV/HLS 协议。
- `flv_timeline.py`、`continuous_processor.py`，实际短回拨后新脚本及关键帧触发双轨统一偏移与修整计数；原始输入及正常 B 站保持。`reconcile.py`、`tail.py`，显式核验已关闭同场最后运行的原始尾片与既有前缀，补登记时历史原下播事件保持，新增全场时长更正事件及审计。
- 相关 Ruff、mypy 通过。无 API/DB 迁移或新依赖。Web 静态入口沿用已验证 ADR-135。

| 实际验证 | 结果 |
| --- | --- |
| `pytest -q tests/test_bili_sources.py tests/test_recording_rolling.py tests/test_hls_input.py` | 61 项通过，21.10 秒。 |
| `PYTEST_ADDOPTS='-k hls' bash scripts/test_m1_pipeline.sh` | 11 项，通过 13.40 秒，包括双平台 HLS 超时后转回 FLV、旧偏好兼容、抖音新鲜 enter FLV。 |
| 后端全量非集成（除 Unix 套接字单项） | 897 项通过，54.93 秒；独立 Unix 项 1 项通过，0.52 秒。 |
| `bash scripts/test_m1_pipeline.sh` | 隔离临时 PG17 共 162 项通过，143.48 秒，退出 0。 |
| 真实 FLV 候选断网恢复 | 6 片 339070ms，新增尾片 39045ms，视频6102、音频7947包全部与原始内容和顺序一致；实际 FFmpeg 6.1.1 派生解码及尾片审计核验通过。B 站真实历史两分卷 SHA-256 零变更、修整及回拨计数均 0。 |

## 发布与实际复核

使用此前已验收 `adr135-timeline` 镜像为基线离线增量构建 `finintel-collector:adr136-flv`、`finintel-playback-api:adr136-flv`，仅追加 `flv136` 隔离源码快照。实际配置比较仅 Collector/API 镜像及源码挂载变更，Collector `aff06d13c9d5`、API `5a8d5119b760` 健康。两个部署门禁及一次恢复前门禁均为空，未使用豁免，未中断其他博主录制；7 个服务健康、7 处后端变更源码摘要均一致，其他容器没有重新启动。无需迁移。

实际补登记与回放证据见本轮抖音复测记录，正式 `archive_check --require-disconnect` 退出 0（7 次、13 片、574589ms），WebUI 首尾及中段实际解码通过。实际已登记六处跨运行缺口合计 116731ms（墙钟估算）；最后运行部分 TS 待复核。14:30:50.827 抖音监控启用、OFFLINE、错误 0，下一轮 14:30:55.827。真实下一场 FLV 优先及持续录制、真实断流后覆盖、开播下播首尾与五路 72 小时压力仍保留，M1-02 整体进行中。
