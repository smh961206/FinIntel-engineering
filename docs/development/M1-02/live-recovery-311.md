# 双平台录制与下播处理回归

2026-12-26，M1-02、M1-04、M1-07，共用 M0-04、M0-05。对应 AT-003、AT-005、UI-038。[ADR-311](../../adr/ADR-311.md) 已获用户批准。先只读核查，再按授权恢复指定场次。

## 场次证据

在 finintel-demo 按场次 `9ac1668a` 只读关联录制运行、租约日志、媒体分段、任务、模型运行和结算状态。时刻为北京时间。未读取凭据或输出完整请求。

| 环节 | 观测与判断 |
|---|---|
| 发现至关场 | 21:19:31 至 21:56:59。第 1、2、4、5 轮超时收尾，重连出现 FLV 音频配置变化。第 3 轮预检受阻。保留跨配置独立解码与重新核验。 |
| 第 6 轮 | 21:53:52 数据库记录锁定录制租约时语句超时，21:53:53 采集中断，错误类型为 OperationalError。同期时间轴任务完成。日志不能单独证明阻塞者身份。旧时间轴代码会持有续租所需的租约和运行行锁，临时库按相同顺序验证了修复。 |
| 登记 | 第 6 轮有 39 段已登记音频、7 条封存视频记录，已登记视频为 0。原恢复路径将同序号的音频和视频一起比较，日志出现 LeaseConflict。22:58:45 录制保护通过后，从 API 只读媒体挂载按运行 `07c5b50d` 核对 7 个 MKV，大小与 SHA-256 全部匹配。清单范围 1,331,393 至 1,751,871 毫秒，累计 420,478 毫秒。23:00:12 再次通过门禁，FFmpeg 以低优先级、单线程逐片读取第一条音轨和视频轨，启用 -xerror 并输出到空设备。7 次退出码均为 0。未验证跨片连续性或尾片，未登记回放。 |
| 诊断 | 第 1、2、4、5 轮已登记视频共 23 片，累计 1,219,255 毫秒，时间轴跨度 1,315,133 毫秒。差额 95,878 毫秒含片间空档。已确认的 5 处双轨缺口共 43,364 毫秒，位于片内。整场漏录时长未知，不以发现到关场的时间相减估算。 |
| 分段 | `f834481d`、`ae3b47ad` 的失败原因均为源版本或音频缺口变化。没有已结算调用，一项尚未预留，一项已释放。旧任务记为执行异常，模型运行仍标为运行中。历史记录保留，新任务按过期处理。 |
| 总结 | `70fccd21` 第 2 页共 33 条原文，首轮缺引 11 条，修复后仍缺 s3、s4、s10、s19、s21、s26、s27，两轮均结算。后续 `f61ca4c3` 使用本地补全，`28a5b4a6` 概览成功，`36dd74cd` 详述汇编发布为部分完成。未手工重发。 |

## 改动与验收边界

- [时间轴发布](../../../backend/src/finintel/timeline/persistence.py)、[录制租约](../../../backend/src/finintel/recording/lease.py)、[录像前缀](../../../backend/src/finintel/recording/reconcile.py)和[自动续录](../../../backend/src/finintel/recording/retry.py)覆盖同一平台账号的录制保护。检验发布未提交时心跳成功、旧代写入拒绝、数据库争用回滚、音视频同序号恢复、重复恢复、损坏和身份变化。
- [语义分段](../../../backend/src/finintel/transcription/reading_layout_jobs.py)、[模型运行](../../../backend/src/finintel/ai/runtime.py)和[任务执行](../../../backend/src/finintel/runtime/worker.py)覆盖首发与修复前的输入过期，核对取消状态、无迟到发布、预留释放和既有费用保留。
- [总结请求](../../../backend/src/finintel/timeline/edition.py)及[校验](../../../backend/src/finintel/ai/validation.py)覆盖 33 条、500 条和一次修复上限。测试包含模型仍遗漏时的拒绝路径。正式模型的遗漏率尚未验证。
- [任务投影](../../../backend/src/finintel/runtime/task_context.py)、[状态分组](../../../apps/web/src/pages/taskPresentation.ts)、[任务中心](../../../apps/web/src/pages/TasksPage.tsx)和[录制诊断](../../../apps/web/src/pages/live/RecordingDiagnostics.tsx)覆盖列表、分组、详情、场次筛选、时长说明和复制。历史失败只映射已识别原因，不传递异常正文。任务状态一一归组，新增状态遗漏或重复会使测试失败。

## 离线验证

执行前多次运行 `backend/.venv/bin/python scripts/check_live_recovery.py`，当次无受保护对象，未使用豁免。下表均使用合成媒体、隔离数据和模拟供应商。用例有重叠，不合计为不同验收项。

| 命令或范围 | 结果 |
|---|---|
| `bash scripts/test_m1_pipeline.sh` | 初版修复在一次性 PG17 上 257 项通过，退出 0。后续增加真实锁等待和冻结来源断言，按下面的专项套件另验。 |
| `bash scripts/test_m1_pipeline.sh --live-recovery` | 首次扩展套件发现播放用例遗留过期合成运行，对账首条和两平台归档检查共 3 项失败。已在该用例内结束自己构造的运行，未放宽生产对账或归档条件。新增真实行锁超时用例后在新临时库重跑，11 项角色和通道测试、160 项业务测试通过，退出 0。 |
| 在 backend 运行 `.venv/bin/python -m pytest -q --tb=short tests/test_{auto_capture,recording*,spool_tail_recovery,task*,summary*,transcript_summary_plan,live_reading_schedule,reading_layout,web_current,entrypoint_imports,ai_strict_validation,ai_prompts}.py` | 634 项通过，退出 0。Starlette 测试客户端有依赖弃用警告。 |
| 在 backend 对本次 27 个 Python 源文件与测试运行 Ruff 检查、格式检查及 `MYPYPATH=tests:tests/integration .venv/bin/mypy` | 均退出 0。 |
| `pnpm --dir apps/web test --maxWorkers=1`、`typecheck`、改动文件 ESLint 与 Prettier、Vite 输出至临时目录 | 59 个文件、826 项通过，静态检查与构建退出 0。模拟 DOM 的媒体方法提示未实现，构建有大分块提示。 |
| `FININTEL_UI_BUNDLE="$tmp/dist" backend/.venv/bin/python apps/web/scripts/test_tasks_browser.py "$tmp"` | 隔离 Chrome，保留沙箱并拦截接口。1440、1280、1024、768、390、320 六宽度的分组、平铺、直播状态和筛选切换通过，退出 0。 |
| `pnpm --dir apps/web docs:sync`、`docs:check`、`backend/.venv/bin/python scripts/adr_relations.py --check`、无凭据快照中 `scripts/validate_final_design.py`、`git diff --check` | 均退出 0。生成清单无差异。任务查询 6 项、UI 文档 3 项、录制门禁 11 项通过。新增至 `scripts/check_live_recovery.py --verify` 的 20 项单测独立执行通过。未运行完整的全站浏览器套件。 |

## 后续与回滚

2026-12-26 23:04 用户授权补登后，按原账号锁、最后运行、租约代次、归属、删除保护和既有登记重新核验。运行核验通过后，使用 Collector 的 register_capture 在单个短事务内追加 7 片、缺口、恢复标识、审计和回放更新事件。事务内再次确认四类受保护对象均为空。未重建未封存尾片，保留录制中断与尾部未核验状态。

- 片间空档 1,315,133 至 1,331,393 毫秒，按续录接收时钟估算。另核验第 6 轮片内双轨缺失 1,426,009 至 1,433,815 毫秒。全场已确认 6 处共 51,170 毫秒。
- 原 23 片增至 30 片，时长从 1,219,255 增至 1,639,733 毫秒，时间轴终点 1,751,871 毫秒。实际 API 容器读取索引并逐片执行 MP4 和 TS 临时派生，7 片均通过，HLS 连续播放索引包含 7 项。核验和补登命令均退出 0。未手动发起模型任务。
- 无数据库结构迁移。回滚见 [ADR-311](../../adr/ADR-311.md)。版本回滚保留本次恢复的真实录像登记、审计、事件与原件。
