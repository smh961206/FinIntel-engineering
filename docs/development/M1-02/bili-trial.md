# M1-02 B 站限时自动录制联调

2026-12-18。依据 [ADR-064](../../adr/ADR-064.md)，用户仅授权首个启用且有录制授权的 B 站房间，最多 60 秒，零付费。实际选择当时唯一已启用且在播的 B 站会话，目标 20 秒。**真实录制阻塞于 CDN HTTP 403，AT-001 未通过。**

## 运行结果

- 已部署的自动建场版本 faed99c 在原演示环境建立 3 个真实会话，B 站 1 场，抖音 2 场。观察多轮无重复。仅 B 站指定场次允许进入录制预检。
- 首次在媒体请求前拒绝。基础地址已经包含查询分隔符，附加参数从键值对开始。通过该账号常规轮询的脱敏结构检查定位，修正解析并保留首次失败记录。未记录地址、签名、账号或 Cookie。
- 修复后重新核对同一会话及预检失败记录，授权 BrowserContext 成功取得非 DRM AVC FLV 候选。唯一一次 CDN 请求返回 HTTP 403，拒绝原因未确定。没有跟随跳转、切换线路或再次请求。两条 FAILED 运行均已结束，只有第二条标记发出媒体请求，FFmpeg 进程登记和媒体分段均为 0。不能将真实取流、录制、回放或下播收尾标为通过。
- 已撤下试录配置和临时格式诊断，恢复原 finintel-demo 监控，7 个容器健康。确认 capture 和 paid 均关闭、单场授权变量已移除、出口无媒体监听。短时出现其他账号状态查询 ERROR，按 UNKNOWN 处理，不判下播。
- 下一步仅离线比对平台允许的播放条件和授权范围。再次访问真实媒体前须取得可录制的授权来源并明确新范围，不能自动重试本次请求。

## 实现和验证

- 后端 auth/bili_media.py、auth/gateway.py、config/loader.py、config/models.py、entrypoints/auth_collector.py 和 collection/live_poll.py 实现仅 Collector 可启用的单会话模式及独立媒体通道。recording/bili_trial.py、candidates.py、preflight.py、lease.py、supervisor.py 和 collection/live_sessions.py 负责双重核验、租约、完整 FLV 标签、FFmpeg、封存、事件和后续下播确认。
- 临时 PG17 的 bash scripts/test_m1_pipeline.sh 退出 0，早期快照 61 项通过。修正参数拼接后按同一脚本单独运行 tests/integration/test_bili_start.py，9 项通过，含模拟出口、真实 FFmpeg、20 秒合成 FLV 封存及重复触发拒绝。未消耗真实媒体。
- 独立快照基于 35db749 加本轮变更。UV_OFFLINE=1 npm_config_offline=true VITEST_MAX_WORKERS=3 make check 退出 0，后端 371 通过、109 跳过，前端 114 通过，契约、类型、构建和静态设计检查通过。此前默认并发下授权页面有一项超时，降低并发复测通过。新增 403 和跳转用例后，python -m pytest -q tests/test_bili_trial.py tests/test_recording_candidates.py 共 35 项通过。
- 未迁移数据库。运行源码快照 data/releases/bili-p0-v2/collector.yaml 仅固定 Collector 和授权出口源码。保持单场录制关闭。回滚必须保留已结束试录记录及会话跟踪能力，直接回退到 faed99c 将跳过已有录制运行的会话收尾。
