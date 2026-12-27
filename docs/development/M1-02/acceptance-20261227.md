# M1-02 直播主流程验收复核

2026-12-27，按[任务表](../backlog.yaml)的 24 个 ID 复核。结论为 `in_progress`。保留 [12 月 19 日快照](completion-audit.md)，后续以[产品场景](../../product/PRD.md)、[监控节奏](../../adr/ADR-123.md)、[跨轨边界](../../adr/ADR-306.md)和[恢复要求](../../adr/ADR-311.md)为准。五路、72 小时、业务卷容量及真实中断接管仍需各自证据。

## 本机只读观察

- 北京时间 10:28:27，以只读事务、500ms 锁等待和 3 秒语句时限，按账号关联场次并统计非空场次 ID。B 站 26 场，抖音 53 场，均有结束时间。从 12 月 26 日 23:17 的[恢复复验](live-recovery-311.md)至快照时两平台新增场次均为 0。启用直播监控且有游标的 B 站 1 个、抖音 2 个，均为 OFFLINE。历史场数不能证明连续录制成功。未读取凭据、媒体或发起平台探测。
- `backend/.venv/bin/python scripts/check_live_consistency.py --revision HEAD` 比对当时的 `7cef1b21`，返回 1。Collector 所查 5 项和 Scheduler 2 项匹配。另用同一只读摘要方法核对 Collector 的 live_poll、lease、retry、reconcile、automatic 和 platform_sessions，均与 `e0942ebc` 一致。这里比对的是本次改动前的发布基线。
- API 的 recording/dispatch、recording/recovery、transcription/real_correction 与 `017f7103` 匹配，与 `e0942ebc` 不同。主 Worker 和两个批处理 Worker 的 ai/prompt_review 与仓库版本不同。仅据摘要不能判断执行错误。下次发布按各服务实际挂载确认差异来源，勿整栈替换。未将这四个服务记为版本一致。

## 逐项证据与缺口

下表的“本轮回归”均为离线测试。历史证据包括[双平台自动录制与容量](acceptance.md)、[抖音自然场](douyin-live-20261220-2113.md)、[B 站自然场](bili-live-20261220-2048.md)、[监控恢复](monitor-recovery-149-150.md)、[前缀恢复和回放](live-recovery-311.md)及 [Web 验证](../R1.md)。

| ID | 可核对的证据 | 继续验收 |
|---|---|---|
| AT-001 | 旧版两平台有实播，临时库有自动录制 | 新版各连续两场，含同博主双平台隔离、重复 LIVE、手停、封存和恢复 |
| AT-002 | 旧版合成五路有实际重叠、内存及封存统计 | 五场业务并发，逐场核验可看、互不阻塞 |
| AT-003 | 旧场有 7 片视频按轨恢复，临时库覆盖续租与恢复 | 新版自然断流到同场续录、真实缺口两侧解码、下播封存 |
| AT-012 | 临时容器重建、租约接管有历史证据 | 授权的真实恢复窗口、旧代拒写和可见中断 |
| AT-018 | 登录流程和隔离验证有记录 | 已登录监听自然触发本人验证，核对单次交接、取消、原任务恢复 |
| AT-044 | 两平台守卫与异常分类有离线回归 | 实际身份、房间、租约和过期媒体拒绝链路 |
| AT-045 | 已核验房间优先 enter，保留 UID 与 reflow。临时库覆盖先发现及换绑 | 真实快速发现、绑定变化、回退和取流前复核分别留证 |
| AT-053 | 单飞、慢查询与本轮排队后再核对 | 多博主错峰重启和慢请求并发，起点可信时计算 P95 |
| AT-054 | 有离线、未知和续录回归 | 连续 119 秒离线后 UNKNOWN 打断，再完整累计 120 秒，核实不重复取流 |
| AT-055 | 本轮 90 秒模拟时钟、同平台另一账号、停用重开、全新轮询实例、另一平台独立 | 补无等待指令的抖动、错峰、积压峰值与进程级恢复。按 PRD 使用模拟限频 |
| AT-056 | 有身份退避和授权恢复回归 | 验证等待保留最近结果，取消后不重放，真实恢复前复核目标 |
| AT-057 | 已有直播调度与优先顺序要求 | 接入作品后验证并发总量、页间让出及增量不饥饿 |
| AT-058 | 本轮两种游标与作品候选查询在同一临时库核对 | 尚缺作品分页实际抛出限频、两方向真实调度链和重启 |
| AT-059 | 已有抖音专属会话与验证交接 | 同时遇到验证，核对唯一窗口、游标不动、取消和错峰补查 |
| AT-062 | [离线对比](../poc/POC-03/poll-comparison.md)保留 30 秒实验周期 | 真实 A/B 暂缓，正式监控仍为 5 秒 |
| AT-063 | 离线对比和抖音发现回归 | 实际 A/B 暂缓，联合验证等待作品接入 |
| FLOW-17 | 双平台绑定、房间归属、发现回退有记录 | 现行策略下从自然开播到取流的完整证据 |
| CAP-02 | 双平台真实建场与封存有历史记录 | 当前版本连续场次和监控状态转换 |
| CAP-03 | 合成五路与隔离盘压力有记录 | 业务卷硬配额、真实五路或经批准的等效容量证明 |
| CAP-04 | 恢复原片、租约和同运行重连有记录 | 自然中断、真实接管、同场续录与回放 |
| CAP-06 | 旧版 B 站回放与合成 Chrome 可定位 | 新版双平台封存后登录回查、跨断点与窄屏 |
| FLOW-13 | 恢复场次 30 片索引，新增 7 片派生检查通过 | 自然样本跨片 Range、HLS 播放及 429 恢复 |
| UI-004 | 合成页面验证后台播放与标签切换 | 关闭和重开真实直播标签时采集继续，研究场景留待对应模块 |
| UI-006 | 历史时间轴、缺口提示及合成回放可核对 | 新版双平台多缺口定位，缺片仍返回文字 |

## 本轮改动和回归

依照 [ADR-059](../../adr/ADR-059.md) 复用已有监控游标与 [PlatformSessions](../../../backend/src/finintel/auth/platform_sessions.py)。[共享查询](../../../backend/src/finintel/collection/monitor_limits.py)在平台内检查直播和作品已登记的限频，来源开关不影响期限。[LivePoll](../../../backend/src/finintel/collection/live_poll.py) 在选取目标、EOF 复查、排队后及业务读取守卫中复核。较短的第二次限频不缩短已有期限，热重试发现目标失效时结束该轮。没有增加监控通道、平台请求或后台服务。

- 新增的 `bash scripts/test_m1_pipeline.sh --monitor-check` 在修复前 4 例失败，原守卫只核对账号。修复后首次联跑发现旧测试留下 120 秒冷却，后续两条抖音用例被拦。改为在临时库内结束各例自己的模拟期限，保留正式拦截。
- `bash scripts/test_m1_pipeline.sh --live-recovery` 含上述案例、原专用角色与录制链路回归。用本机已有镜像启动独立 PG17。测试账号、媒体和平台响应均为合成。
- 在 backend 运行 `.venv/bin/python -m pytest -q --tb=short tests/test_{auto_capture,recording_prefix,recording_read,recording_supervisor,spool_tail_recovery,douyin_discovery_retries,douyin_offline,identity_recovery}.py`。首次 393 通过、1 项临时套接字受限，获准重跑 394 通过，退出 0。保留 Starlette 客户端弃用提示。变更的四份后端文件通过 Ruff 及 mypy。
- 尚未接入作品调度，游标之外的账号解绑删除、已发出的请求及媒体长连接不在本轮冷却证明范围内。

下一场在授权范围内按平台账号、绑定版本、场次和运行记录发现时间、首包、连续收件、缺口、封存、回放、任务及费用。未知真实开播时间时只计算发现至首包耗时。分别记录自然场次与隔离故障，禁止主动制造风控或中断在途录制。

## 最终复测与定向发布

- `bash scripts/test_m1_pipeline.sh --live-recovery` 在临时 PG17 完成 4 项监控冷却、11 项角色与通道、160 项业务回归，退出 0。后续复核发现旧轮次迟到的 90 秒限频会被较新轮次的 5 秒期限挡掉。补丁仅在两次均限频时延长已有期限，不以旧观测覆盖新状态。最终 `bash scripts/test_m1_pipeline.sh --monitor-check` 4 项通过，在 backend 执行 `.venv/bin/python -m pytest -q tests/test_auto_capture.py tests/test_entrypoint_imports.py --tb=short` 173 项通过，均退出 0。
- 北京时间 10:44:51 至 10:46:11，按 `0d3f108d` 更新 finintel-demo 的 Collector。沿用 ADR-311 实际挂载，替换 live_poll.py 并新增 monitor_limits.py。运行镜像断网导入成功，九服务健康。基线、配置和回退差异验证后，确认无在途扫码，切换前重新检查录制。使用原 Compose 配置叠加本轮只读挂载并执行 `up -d --no-deps --no-build --pull never --wait --wait-timeout 105 collector`。准备与发布退出 0。各次保护检查均未发现受保护对象，未使用豁免。挂载 291 份文件与容器逐项一致，镜像未变，其余八个服务实例未变。未替换版本有差异的 API 和 Worker。
- 10:46:49 在只读事务复核，B 站 1 个、抖音 2 个启用监控账号均 OFFLINE，末次成功观测在 10:46:45～47。上次发布基线以来仍无新场次，不能判定实播已通过。下一步继续核对自然样本。
- 仅切换源码，无迁移、清理和主动平台测试。回退材料保留在 `data/releases/m102-collector-0d3f108d/`，核对原挂载与 `rollback.json` 并重查保护后只回退 Collector。本轮未执行回退。媒体换线和新取流各有独立守卫，此次证据仅适用于直播监控、EOF 与热重试再探测及候选查询。
