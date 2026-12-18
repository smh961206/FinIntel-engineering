# M1-02 B 站限时自动录制联调

2026-12-18。依据 [ADR-064](../../adr/ADR-064.md)，用户仅授权首个启用且有录制授权的 B 站房间，最多 60 秒，零付费。实际选择当时唯一已启用且在播的 B 站会话，目标 20 秒。**初次遇到 CDN HTTP 403。人工复核后已完成一次真实限时录制与本地回放解码。长期录制、真实下播收尾及 AT-001 整体验收仍未完成。**

## 首轮结果（已结束）

- 已部署的自动建场版本 faed99c 在原演示环境建立 3 个真实会话，B 站 1 场，抖音 2 场。观察多轮无重复。仅 B 站指定场次允许进入录制预检。
- 首次在媒体请求前拒绝。基础地址已经包含查询分隔符，附加参数从键值对开始。通过该账号常规轮询的脱敏结构检查定位，修正解析并保留首次失败记录。未记录地址、签名、账号或 Cookie。
- 修复后重新核对同一会话及预检失败记录，授权 BrowserContext 成功取得非 DRM AVC FLV 候选。唯一一次 CDN 请求返回 HTTP 403，拒绝原因未确定。没有跟随跳转、切换线路或再次请求。两条 FAILED 运行均已结束，只有第二条标记发出媒体请求，FFmpeg 进程登记和媒体分段均为 0。不能将真实取流、录制、回放或下播收尾标为通过。
- 已撤下试录配置和临时格式诊断，恢复原 finintel-demo 监控，7 个容器健康。确认 capture 和 paid 均关闭、单场授权变量已移除、出口无媒体监听。短时出现其他账号状态查询 ERROR，按 UNKNOWN 处理，不判下播。
- 下一步仅离线比对平台允许的播放条件和授权范围。再次访问真实媒体前须取得可录制的授权来源并明确新范围，不能自动重试本次请求。

## 403 复核与离线修复

对照 POC-03 的 stage_b2.py 和 live_recorder.py，正式出口原先只发送站点根地址作为来源，缺少具体房间与 Origin。现由已核验标准房间号生成来源，并使用明确的 FinIntel 客户端标识。该差异无法单独证明上次 403 的原因。未复用 POC 私有请求头、备用地址或历史授权。

出口与 Collector 区分 HTTP 403 和连接中断。录制状态、事件及会话查询沿用已有字符串字段。遇到新拒绝时工作台显示“需核查权限”，无录制内容时不读取文稿、时间轴和播放器。已拒绝场次不自动重试，旧 FAILED 记录保留。涉及 auth/bili_media.py、recording/bili_trial.py、recording/supervisor.py、LivePage.tsx 及相应测试。无数据库迁移，升级与回退均须同步切换 Collector 和授权出口，默认关闭试录。

## 实现和验证

- 后端 auth/bili_media.py、auth/gateway.py、config/loader.py、config/models.py、entrypoints/auth_collector.py 和 collection/live_poll.py 实现仅 Collector 可启用的单会话模式及独立媒体通道。recording/bili_trial.py、candidates.py、preflight.py、lease.py、supervisor.py 和 collection/live_sessions.py 负责双重核验、租约、完整 FLV 标签、FFmpeg、封存、事件和后续下播确认。
- 临时 PG17 的 bash scripts/test_m1_pipeline.sh 退出 0，早期快照 61 项通过。修正参数拼接后按同一脚本单独运行 tests/integration/test_bili_start.py，9 项通过，含模拟出口、真实 FFmpeg、20 秒合成 FLV 封存及重复触发拒绝。未消耗真实媒体。
- 独立快照基于 35db749 加本轮变更。UV_OFFLINE=1 npm_config_offline=true VITEST_MAX_WORKERS=3 make check 退出 0，后端 371 通过、109 跳过，前端 114 通过，契约、类型、构建和静态设计检查通过。此前默认并发下授权页面有一项超时，降低并发复测通过。新增 403 和跳转用例后，python -m pytest -q tests/test_bili_trial.py tests/test_recording_candidates.py 共 35 项通过。
- 未迁移数据库。运行源码快照 data/releases/bili-p0-v2/collector.yaml 仅固定 Collector 和授权出口源码。保持单场录制关闭。回滚必须保留已结束试录记录及会话跟踪能力，直接回退到 faed99c 将跳过已有录制运行的会话收尾。

2026-12-18 基于 7239949 及上述修复的独立快照，离线回归未接入真实媒体。以下命令退出 0。

- `UV_OFFLINE=1 npm_config_offline=true VITEST_MAX_WORKERS=3 make check`，后端 374 项通过、110 项跳过，前端 115 项通过。类型、构建、契约和设计检查通过。
- `bash scripts/test_m1_pipeline.sh`，临时 PG17 通过 63 项。新增拒绝用例确认运行结束、无进程或媒体目录、平台仍为 LIVE、会话仍为 ACTIVE，再次触发与重启均未发出第二个请求。合成 FLV 成功用例仍能封存。
- `cd backend && .venv/bin/python -m pytest -q tests/test_bili_trial.py`，12 项通过。模拟 HTTPS 响应，覆盖房间来源、无凭证请求、200、403、拒绝重定向和日志脱敏。

## 当前场次一次人工复核

用户确认房间公开且有录制许可，后将下一场额度改为本场一次，已取消下一场计划。仅对已核对的旧拒绝记录绑定单次授权，见 ADR-064。新增 entrypoints/auth_collector.py 和 recording/lease.py 的入口与事务内复核。目标 20 秒，零付费。

### 复核结果

- 仅对当前已核验会话启用一次试录。LIVE 轮询自动触发，重新获取官方播放信息，本次未再出现 403。原失败记录保留。无法单独归因于请求头变化或播放地址刷新。
- 运行终态 STOPPED，数据库登记 VIDEO 区间 0～20066 ms。1 个 MKV，1696104 字节，H.264 1280×720，AAC 48 kHz，4 个 TS。目标时长按完整标签截止，容器时长为 20.066 秒。出口在限时管道关闭时记录 ConnectionResetError。未重取。
- 本地 Collector 容器中 sha256sum -c 校验 manifest.json 及 MKV 与数据库摘要一致，ffprobe 检查流信息，ffmpeg -xerror 完整解码音视频，均退出 0。API 容器内只读调用 playback_index 和 session_query 得到一个可用片段，使用回放处理函数转封装临时 MP4 并完整解码通过。未验证本片浏览器端播放。
- 基于 20e017f 加本轮改动，独立快照执行 `UV_OFFLINE=1 npm_config_offline=true VITEST_MAX_WORKERS=3 make check` 退出 0。后端 374 项通过、111 项跳过，前端 116 项通过。另行执行 `bash scripts/test_m1_pipeline.sh` 退出 0，临时 PG17 通过 64 项，含错误复核记录、复核后拒绝、重启不重取和模拟媒体封存。
- 已撤回单场授权配置，确认 Collector 录制与付费均关闭，媒体出口不再监听，未部署下一场自动试录。原监控继续。授权额度已用完。保留录像和两条历史失败记录。无数据库迁移，回退时同步恢复出口与 Collector，前端恢复前一版入口。
