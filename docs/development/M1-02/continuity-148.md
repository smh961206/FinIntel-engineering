# M1-02 双平台停滞与下播复核

2026-12-20。对应 AT-001、AT-003、UI-007 和 [ADR-148](../../adr/ADR-148.md)。代码提交 `4608c51`。本轮没有切换博主监控平台，也没有开启额外平台拉流。

## 证据与范围

[19:05](douyin-long-live-20261220-1905.md) 和 [19:22](douyin-long-live-20261220-1922.md) 均为抖音，用户确认正常下播。两次 FLV 均首连成功，最后收件至首次确认离线分别约 47.5 秒和 25.2 秒。末次收件后尝试重连不能证明在播中断。新一场六片共 318886 毫秒，片界相差 2 毫秒，原件与归档的全部 13200 个音视频包逐轨匹配。历史删除标记出现后没有继续访问媒体。保留平台第一帧和最后一帧是否送达的不确定性。

| 观察与风险 | 处理方式 | 主要文件 |
| --- | --- | --- |
| 会话排空时仍显示旧的直播状态，可能误报在播未录制 | 同账号、会话和绑定版本投影有效监控。陈旧或未知等待确认。修复搜索条件求值及搜索标签 | `live_read.py`、`sessionPresentation.ts`、`RecordingNotice.tsx` |
| 收不到媒体时还在累计时长 | FLV、HLS 核对同一运行的超时和最新收件。停滞回退确认值，恢复从新样本走时 | `live_read.py`、`SessionInfo.tsx`、`LiveWorkbench.tsx` |
| 慢监控可能推迟确认，候选切换不能等它完成 | 双平台保持 FLV 优先、HLS 备用。FLV 失去进度后并行复核，沿用冷却和互斥，退出回收任务。EOF 后拒绝迟到旧探测作为续录依据 | `recording/bili_trial.py`、`collection/live_poll.py` |
| 抖音主探测慢、数字 UID 离线时可能串行等待 | 提前核对当次房间，一轮只探一次，仍保留迟到的 LIVE、身份和限流信号。没有修改 UID 到长期房间号的自动发现链 | `collection/live_poll.py` |
| 共享请求取消导致其他等待者丢失错误分类 | 等待者独立复验授权，已知的限流、验证与拒绝保留原分类，未取得结果的取消按临时中断处理 | `auth/douyin_session.py` |
| 播放器在收尾时误报没有录像 | 保留跟随意图，停滞或待确认时标明本地片段。旧窗口撤下前保持五秒刷新。正常到达终点时保留重播入口，缺口和待续录场景分别处理 | `api/live.ts`、`LivePage.tsx`、`Playback.tsx` |

以上包含两场实测问题、合成演练复现问题及代码审查发现的时序风险。缺少在播断流场景，不推断实播重连成功率。延续项目已有的 FLV 优先与自动换线方案，本轮没有复制第三方源码或引入依赖。

## 验证记录

隔离代码树 `f147712f49ed96f2ff9b4f3f340ba1973a6ee22f` 排除了并行进行的诊断弹窗与片内缺口展示改动。临时工作目录 `/private/tmp/finintel-1923-6KLIRTU3`。以下均使用测试夹具，实际数据查询与浏览器演练另列。

- 后端修改范围执行 `ruff check`、`ruff format --check`、`MYPYPATH=tests/integration:tests mypy src` 加五个变更测试文件，退出 0。类型检查覆盖 221 个文件。执行 `python -B -m pytest -q -p no:cacheprovider tests/test_douyin_offline.py tests/test_auto_capture.py tests/test_douyin_identity.py tests/test_recording_read.py --tb=short`，240 通过，退出 0，保留 Starlette 的弃用警告。
- `pnpm api:generate` 同步 `openapi.yaml`、`tests/contracts/api-examples.json` 与生成的 `schema.ts`。新增两个可选只读布尔字段。隔离前端运行 `pnpm api:check`、`pnpm typecheck`、变更文件 ESLint 和 Prettier、`pnpm exec vite build` 均退出 0，保留包体积提示。最初四处测试把平台未知断言为直播中，改为验证跟随本地片段并保留播放操作。两次中间回归分别遇到详情重试和添加博主按钮异步等待超时，单独复跑 38 项通过。最终 `pnpm exec vitest run --maxWorkers=1 --reporter=dot` 共 22 文件、347 通过，退出 0。测试环境仍输出部分 MSW 未匹配请求和 jsdom 媒体能力提示。
- Chrome 本机合成流演练使用临时 `fixture3.py`、真实播放器与 14 段 6 秒测试媒体，未接平台。顶部停滞与未知阶段均显示确认值 30 秒，跟随本地片段。续接后从 60.062 秒缓冲到 64.037、74.423 秒正常播放。停止后第 70.1 秒索引切换，显示「等待下播确认 · 已停止」。修复前等长窗口终点误报没有录像，修复后时间轴 84000 毫秒，视频位置 83.999 秒，点击重新播放后从 0.156 秒推进到 6.997 秒，无媒体错误。随后补充了自然 EOF 后重新确认在播的字段和测试，该分支仅做自动化验证。
- 用新版 SQLAlchemy 生成限时只读详情与搜索查询，在正式 PostgreSQL 上按用户本场会话过滤，均得到 CLOSED、OFFLINE、STOPPED、停滞为假、318886 毫秒。待确认和停滞标签未命中。查询不修改会话、媒体或监控。

## 门禁和剩余验收

在其他博主录制时仅做只读复核和隔离低优先级检查。实测结束后保护门禁发现李大霄抖音会话 ACTIVE、游标 LIVE、运行 RECORDING 和有效租约，返回 1。未使用申明辉豁免，部署步骤退出。等待自然结束后再复查。无数据库迁移，无历史回填。发布或回滚须先检查双平台门禁，按服务切换只读源码和 Web 静态入口。

待验证抖音和 B 站各自真实长场，记录开播端时间、首媒体和下播端最后画面，观察在播自然断流恢复及真实 HLS 备用切换，复查关场后的完整解码、逐包对账及 WebUI。保持 M1-02 为进行中。

## 20:47 发布复核

用户通知李大霄下播并授权继续后，首次检查仅剩申明辉 B 站标准房间 8877477 的 SUSPECT_END，没有运行或租约。仅隔离测试允许该例外。20:39:19 自然关场。奇点财情 B 站和李大霄抖音曾短暂出现 UNKNOWN，阻止发布步骤，等待自然恢复后重新检查。

- 后端执行 `python -B -m pytest -q -p no:cacheprovider -m 'not integration' tests --tb=short` 通过 1154，按标记排除 237，退出 0。保留一条 Starlette 弃用提示。
- 独立临时 PG17 执行 `bash scripts/test_m1_pipeline.sh` 首次 183 通过，2 失败。双平台收件停滞用例用对象身份比较独立数据库事务重读的账号。改为核对首次复核的账号主键、会话与停滞时间，保留换线、任务回收和媒体连续性断言。测试文件 Ruff、格式及 mypy 通过。重跑 185 通过，退出 0。未修改正式数据库。
- 并行发布的 Web 版本 24c432e 包含本次改动。保留现有首页，未重发旧包。该版本 `pnpm api:check`、`pnpm typecheck`、`pnpm exec vitest run --maxWorkers=1 --reporter=dot` 退出 0，22 文件 350 通过。发布前后均校对 16 个运行资源与 HTTP 首页。
- 预检确认仅只读源码挂载变化。两个服务逐次更新前门禁均为空，部署没有使用豁免。按 collector、api 顺序执行 `docker compose -p finintel-demo … up -d --no-deps --no-build --pull never --wait --wait-timeout 95 <单服务>`，退出 0。运行目录 continuity148-4608c51，四个源文件摘要一致，七个服务健康。回滚可在重新通过门禁后逐服务恢复 continuity147-755bc7b 的挂载。
- 正式 Role.API 只读复核监控列表、已结束搜索和详情，B 站样本 CLOSED、STOPPED、23042 毫秒一致。发布后门禁为空。申明辉 B 站开启且观测离线，抖音监控关闭，未改动开关。仍待新版双平台真实复测。
