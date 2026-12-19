# 首录前等待与瞬时 reflow 业务拒绝

2026-12-19。决策见 [ADR-112](../../adr/ADR-112.md)。范围是申明辉抖音真实场次 `8aa447e6-98e1-4157-8f78-f2535b4138e4` 开头的错误暂停及首次直连 `reflow` 的瞬时业务拒绝。

## 真实证据

- 20:11:12 首次直连 `reflow` 以 `reason=business` 回退；随后授权取流页返回 `ENTER_NOT_LIVE`。第 1 轮在预检阶段失败，没有请求或写入媒体。
- 20:11:44 下一次新鲜 LIVE 观测启动第 2 轮并持续录制至自然下播。旧版把 `0～31382 ms` 登记成 `CAPTURE_PAUSE`，归档实际为 1 次封存、8 片、442257 毫秒。原始缺口与媒体保持原状。
- 修复后只读回放检查返回 `playback_origin_ms=31382`，原始数据库缺口仍为 `CAPTURE_PAUSE / WALL_CLOCK_ESTIMATE`。WebUI 不再显示“录制暂停”，播放器和页头统一从首份真实媒体计零：`00:00:00 / 00:07:22`。
- 真实 Chrome 从开头播放时 `currentTime` 正常推进、`readyState=4`、无媒体错误；定位到尾部后自然播放至 442.449 秒结束，控件显示 `00:07:22 / 00:07:22`，浏览器无报错。
- 真访问没有重新触发平台请求。首次 2 秒后单次业务重试由离线契约验证；下一场自然抖音开播继续只读观察是否实际命中该瞬时异常，不能由历史样本假定平台以后不会返回业务拒绝。

## 离线验证

- `backend/.venv/bin/pytest -q backend/tests/test_douyin_direct.py backend/tests/test_auto_capture.py --tb=short`：115 项通过。覆盖仅 `reflow` 的首次 `business` 等待 2 秒重试一次、第二次仍失败立即回退、其他错误不重试，以及历史来源偏移必须有无媒体预检失败证据。
- `pnpm exec vitest run src/pages/live/LiveWorkbench.test.tsx --maxWorkers=1`：75 项通过。覆盖首录前等待不出现在进度条和录像缺口、控制时间从零开始、录像开始后的 `CAPTURE_PAUSE` 与 `DISCONNECT` 保持。
- `PYTEST_ADDOPTS="-k 'douyin_record_recovery and enter'" bash scripts/test_m1_pipeline.sh`：临时 PG17 6 项通过。覆盖首轮 `ENTER_NOT_LIVE` 无媒体失败后自动重试 `start_ms=0` 且无 `RecordingGap`；媒体失败后的恢复与人工复核仍保留暂停。
- 后端全量非集成 754 项通过；另 1 项只用本机临时 Unix 套接字的既有测试受沙箱阻止，在沙箱外单独复跑通过。Web 全量单 worker 278 项通过。Ruff、格式、mypy 195 个源文件、TypeScript、ESLint、Prettier、生产构建、OpenAPI 与生成契约通过。

## 发布与回滚

- 代码提交 `d5cc6fe`。发布目录 `data/releases/startwait112-5nefZt`。API 以 `retry-unlimited-888305f/api-src` 为基线只替换 `recording/playback.py`；Collector 以 `endfix110-JvyyaP/collector-src` 为基线只替换 `auth/douyin_direct.py`、`recording/bili_trial.py` 与 `recording/lease.py`。四个文件与提交 blob 的 SHA-256 一致。
- 发布前及每次重建前只读门禁均为 `protected_nonexempt=0, exempt=0, total=0`，没有豁免对象。首次按错误示例环境文件重建 API 时，创建的挂载路径不存在，Docker 在创建阶段拒绝，旧 API 保持健康；改用实例记录的 `.env.example` 与 `persistence-jVum5h/persist.env` 后校验成功。
- API 实例由 `f976b8bf1734` 更新为 `bd9b09991284`，Collector 由 `1e437d4aa68f` 更新为 `3d3d33f29ed4`，两者健康。DB、Worker、Scheduler、Web、auth-egress 五个实例未重建，七个服务健康且 `/healthz` 为 `ok`。
- Web 容器未重建，新入口 SHA-256 为 `4eec5f9d67948283400b9ce7a7ccd5c7d94613f4b55b9c6df303f361cdce462e`，8080 实际返回与发布快照一致。无数据库迁移。
- 回退时先确认空闲，恢复 API 源码 `retry-unlimited-888305f/api-src`、Collector 源码 `endfix110-JvyyaP/collector-src` 及旧 Web 入口，仅重建对应服务；原缺口、媒体、运行、归档与历史时间不回写。
