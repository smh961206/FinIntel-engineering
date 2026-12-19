# 临时录制失败投影与候选全轮换

2026-12-19。对应 [ADR-116](../../adr/ADR-116.md)，范围是 M1-02 / AT-001、AT-003、AT-044、AT-045、AT-054、AT-056 与一次真实事故的状态和取流修复。无数据库迁移。

## 真实事故

申明辉抖音场次 `9e109a77-b55b-4b09-8458-75f3fff04f3a`：

- 21:16:50 自动创建第 1 轮；21:17:10 以 `FAILED / PRECHECK` 结束，脱敏记录为 `media_requested=true`、`media_attempts=1`、`media_failure=NETWORK`，未产生媒体。
- 21:17:56 自动创建第 2 轮；21:17:59 以同一分类结束，仍只尝试首个候选。
- 两次失败都立即把状态投影成红色“录制失败”，进入下一轮后又把累计次数贴在“直播中 · 录制中”徽标后。页面事实准确，但把仍在自动恢复的临时失败显示成了最终结论。
- 21:18:27 自动创建第 3 轮并进入 `RECORDING`，21:22:51 以 `STREAM_ENDED` 自然停止，21:25:16 场次 `CLOSED / OFFLINE`。最终 5 片、262,459 毫秒，归档和真实浏览器回放通过。

## 对照 DouyinLiveRecorder

只读核对 MIT 项目 `DouyinLiveRecorder@f731dd283fa3035695d809e9829a56c90ac959af`：

- `main.py::start_record` 在直播期间持续运行尝试循环；短暂失败后按延迟再次检测和取流，不把每一轮内部失败直接暴露为最终状态。
- `src/stream.py::get_douyin_stream_url` 首选检查不可用时选择其他已返回的线路。

FinIntel 只采用“同一场保持在播尝试”和“备选线路轮换”两点。没有复制上游代码，不使用固定 Cookie、不关闭 TLS、不执行 Shell/JS，也不改变授权、主播、场次、绑定、DNS、证书、实际对端和单一上游约束。

## 实现

- `recording/bili_trial.py`：抖音常态自动录制在同一次 `prepare` 内逐个使用当前官方响应中已核验的全部 AVC FLV 候选。遇到 `MEDIA_TEMPORARY`、`MEDIA_NOT_FOUND`、`MEDIA_REDIRECT_REJECTED`、首包中断或出口连接临时错误时关闭旧连接，继续下一候选；每次仍计数并受 55 秒总超时。权限拒绝、限流、非法 FLV、其他目标或格式错误及候选耗尽仍停止。
- `live_read.py`：只读会话投影在最新运行确为可自动重试的 `FAILED` 且会话仍未结束时返回派生值 `RETRY_WAIT`。终止失败、手停或已关闭场次不转换；数据库原始运行状态、失败次数和媒体证据不改写。
- `RecordingNotice.tsx` / `sessionPresentation.ts`：“等待自动重试”使用说明色和刷新图标，不触发红色告警；说明上次失败原因和下一轮会自动尝试。重试次数只在悬停、聚焦、点按说明与无障碍文本中出现，徽标只显示“直播中 · 录制中”。
- `recording/archive_check.py`：默认从会话所属账号读取实际平台，显式传入不同平台时拒绝核验，防止再把抖音场次误按 B 站查询。

## 验证

- `PYTEST_ADDOPTS="-k auto_record --tb=short" bash scripts/test_m1_pipeline.sh`：退出码 0，**33 passed**，包含抖音首候选 503、404、首包中断后同一轮第二候选成功，全部候选临时失败仍停止并尝试两项，原有 B 站、权限、限流、续录、孤儿接管与重放回归全部通过。
- `bash scripts/test_m1_pipeline.sh`：退出码 0，**126 passed**。
- 后端 `PYTHONPATH=src .venv/bin/python -m pytest -q tests --ignore=tests/integration --tb=short`：**770 passed**；唯一 Unix 套接字权限用例在严格沙箱内被阻止，按既有方式在沙箱外单独复跑 **1 passed**。
- `pnpm test --maxWorkers=1`：**20 files / 279 tests passed**，包含“等待自动重试”不触发红色告警、重试次数不再成为徽标后缀、恢复录制后撤下等待说明。
- Ruff、格式检查、变更 Python 源文件 mypy、TypeScript、ESLint、Prettier、OpenAPI 生成一致性检查均退出 0；`pnpm build` 退出 0（仅保留既有大分片提示）。部署复验在下节记录。

## 发布与回滚

提交 `d3e5122`，发布目录 `data/releases/retry116-d3e5122.oG4Sai`。部署前及最终门禁均为 `protected_nonexempt=0`、`exempt=0`；本轮只重建 API 与 Collector，未重启 DB、Worker、Scheduler、授权出口或 Web 容器，无数据库迁移。

- API：`bd9b09991284 → 02ebc7b761a3`，21:43:29 就绪并健康；挂载本次 `api-src`。`/app/src/finintel/live_read.py` 与 `/app/src/finintel/recording/archive_check.py` 的 SHA-256 分别为 `0a42defd…7631b`、`b5fbf01b…797b`，与提交一致。
- Collector：`3b56440b5a57 → 3a175a389360`，21:43:21 就绪并健康；挂载本次 `collector-src`。`/app/src/finintel/recording/bili_trial.py` 的 SHA-256 为 `de3e4054…c056`，与提交一致。
- Web：新入口 `index-CbZxRcwM.css` / `index-DnQjGvst.js`，入口 SHA-256 `e6af244b…12c7`；本机 8080 实际响应摘要与构建产物一致，`/healthz` 返回 200，旧哈希资源保留供旧页面使用。Web 容器实例未变。
- 发布后第一次通用归档调用期间，21:44:04 与 21:44:07 出现两条 `local / delete_live_record` 审计，随后 Scheduler 按删除标记清理两场（含本场 `9e109a77…`）的录像；21:44:31 另有 `local / creator.live_platform` 更新。它们不是本轮任何命令或归档审计发出的写操作。清理发生时归档核验正在读取媒体，因此中途报错；数据库随后明确为 5 个 Blob `deleted`、5 个 Artifact 已释放。此前 21:26 已用显式抖音平台核验本场 1 次封存、5 片、262,459 毫秒通过；删除后无法再对原对象完整解码，也不能用当前已删除场次宣称发布后归档通过。工具自动平台识别的单元测试通过，发布后调用已越过平台查询进入回放索引，未再错按 B 站查询。
- 当前申明辉的 B 站和抖音 `live_enabled` 均为 false，活动场次为 0。下一场自然直播真实复验须在用户重新开启对应监控后进行，本轮不修改用户监控选择。

回滚在业务空闲时恢复 API 到 `startwait112-5nefZt/api-src`、Collector 到 `naturalboundary115-wm14qJ/collector-src`，Web 恢复 `startwait112-5nefZt/web-dist/index.html`；原始运行、失败记录、已删除对象、媒体和审计不回写。
