# 系统设置就地处理与三项实机核对

2026-12-29 · M1-06 主责，关联 M1-02、M1-03、M1-09、M0-F04。承接[八分区登录验收](system-settings-20261229.md#本机发布与登录验收)。用户指出在新设置中查状态、改配置需要来回跳转，要求处理两条尾音提醒、财经凭据加载和没有成功备份记录。本人处理抖音验证。保留 D15 八个分区、旧入口、全体账号的录制保护和费用准入。只改系统设置的界面。

## 现场基线

- 主线 `55a45df9`，运行版本按实例清单独立核对。12 月 29 日 20:04 全账号四类保护为空。后续须按操作复查。验收门槛为 UI-014、UI-035、UI-043、AT-004、DB-09 和手动备份的完整性核对。M3-03、M5-01 和 M5-05 正式前置与验收独立。
- 两场均已关场，录像迟于转写登记。原告警要求核实末尾是否有讲话。现有 ADR-327 在新关场时互核，历史清单缺续接证据或已冻结，不能借本轮自动重发任务。
- 财经凭据接口只有保存版本，Web 固定输出生效待确认。POC-07 按需取用，正式财经查询尚未开放。需验证真实已发布凭据能否在本机解密和按供应商校验，禁止把已保存推断为后台业务已启用。
- 旧升级前导出文件未登记为手动备份。库内没有备份作业，备份目录与项目同盘。默认备份不包含音视频，只有业务库和清单可在本机独立验证。不得将旧文件、同盘副本或短期临时恢复计为自动异盘备份。

## 方案前置核对

12 月 29 日 GitHub 公开检索并对照源码、测试和版本，以下仓库均未归档。源码日期为本次检查的分支提交日期，发行版本分开看。只借鉴原理，未运行外部项目测试、复制源码或增加依赖。

| 目标和检索词 | 实现与测试 | 对比及取舍 |
|---|---|---|
| 就地查状态和处理，`repairs dashboard`、`repairs path:test` | Home Assistant frontend，12 月 29 日，[面板](https://github.com/home-assistant/frontend/blob/7ef5fa5cf3b44464dfed5acd01467c2d3776b203/src/panels/config/dashboard/ha-config-dashboard.ts#L423-L447)、[异常归属测试](https://github.com/home-assistant/frontend/blob/7ef5fa5cf3b44464dfed5acd01467c2d3776b203/test/data/config_entry_health.test.ts#L88-L142)、[20261125.7](https://github.com/home-assistant/frontend/releases/tag/20261125.7) | Lit 面板优先显示相关异常，正常状态不额外报错。复用本地 React 查询、已具备权限校验的编辑组件和焦点返回，不引入第二套设置。 |
| 凭据取用，`credentials_file`、`Fetch SecretReader` | Prometheus common，12 月 23 日，[读取器](https://github.com/prometheus/common/blob/4480bd0833ee06701ffa8710a086a9aa9d8848ae/config/http_config.go#L770-L819)、[密钥不存在测试](https://github.com/prometheus/common/blob/4480bd0833ee06701ffa8710a086a9aa9d8848ae/config/http_config_test.go#L949-L989)、[版本记录](https://github.com/prometheus/common/releases) | Go 取用凭据和联机请求分别处理。沿用安装标识、加密密钥环、版本与字段检查，不复制明文文件或向外发请求。 |
| 证据与告警，`Resolved path:dispatch`、`framemd5 path:tests/fate` | Alertmanager，12 月 19 日，[解除前核对](https://github.com/prometheus/alertmanager/blob/448acfea2e7a9ac15e4b2d678a7e5e6e552e1700/dispatch/dispatch.go#L1075-L1094)、[测试](https://github.com/prometheus/alertmanager/blob/448acfea2e7a9ac15e4b2d678a7e5e6e552e1700/dispatch/dispatch_test.go#L1294-L1320)、[v0.35.1](https://github.com/prometheus/alertmanager/releases/tag/v0.35.1)。FFmpeg，12 月 29 日，[逐包标识](https://github.com/FFmpeg/FFmpeg/blob/d54a7f72202e186fa0e575fd24f6a083a4140938/libavformat/hashenc.c#L343-L367)、[PCM 测试](https://github.com/FFmpeg/FFmpeg/blob/d54a7f72202e186fa0e575fd24f6a083a4140938/tests/fate/pcm.mak#L85-L95)、[n7.1.1](https://github.com/FFmpeg/FFmpeg/releases/tag/n7.1.1) | 参考逐包比对、告警与恢复证据对应的思路。复用现有 `extract_tail` 和巡检事务。独立保存核听补记，保留原录像、音频范围、转写、引用、报告及账本。 |
| 手动备份，`pg_export_snapshot`、`manifestValidate` | PostgreSQL，12 月 29 日，[导入快照](https://github.com/postgres/postgres/blob/bd97ae1a9c2a3ac788eeb2c432009e1501f29af4/src/bin/pg_dump/pg_dump.c#L1560-L1599)、[锁等待测试](https://github.com/postgres/postgres/blob/bd97ae1a9c2a3ac788eeb2c432009e1501f29af4/src/bin/pg_dump/t/002_pg_dump.pl#L456-L477)、[17.12](https://www.postgresql.org/docs/17/release-17-12.html)。pgBackRest，12 月 26 日，[清单](https://github.com/pgbackrest/pgbackrest/blob/6aa6d2c45e0935ac197e01ad3ba24345d8bb56cb/src/info/manifest/manifest.c#L777-L816)、[缺少摘要测试](https://github.com/pgbackrest/pgbackrest/blob/6aa6d2c45e0935ac197e01ad3ba24345d8bb56cb/test/src/module/info/manifestTest.c#L1724-L1747)、[发行记录](https://github.com/pgbackrest/pgbackrest/releases) | 物理集群备份增加运行要求。本机沿用 PG17 [逻辑导出](https://www.postgresql.org/docs/17/app-pgdump.html)和[隔离恢复](https://www.postgresql.org/docs/17/app-pgrestore.html)，使用同一快照核对清单和恢复结果。只登记经校验的本次手动副本，不启动调度或恢复线上实例。 |

## 改动与隔离验证

系统概况保留已确认的八分区。第一屏显示录制、今日结算、可用空间、最近备份、平台授权和具体提醒。常用配置复用现有密钥、服务参数、授权和数据源编辑组件，点击后仍在原分区。版本和变更按需展开，深链仍可定位，关闭回到来源按钮。本人验证只展示，用户自行处理。查询告警列表不请求通知详情。未核实与未配置分开显示，旧接口缺字段不会误报通过。

| 项目 | 限制与验证 |
|---|---|
| 两场核听 | 20:09 本机门禁为空。对两条提醒逐场核对末次运行、恢复标记、片段摘要、AAC 接头唯一性、跨片边界和重叠缺口。两段提取结果分别有 327、440 个音频包，实听均有讲话。录音和原文不入 Git。独立补记规则见 [ADR-327](../../adr/ADR-327.md)，未凭核听改写转写和总结。 |
| 本机备份 | 20:19:07 至 20:19:34 通过 PG17 导出一致快照，归档 122,706,536 字节，另存 11,952 条媒体清单。排除会话数据、主密钥和音视频，凭据仍为密文，已登记的可用图片为零。核对摘要、归档清单，断网、无宿主挂载的临时 PG17 空库完成单事务恢复。核对 89 张表各自行数、203 个索引、扩展和版本，两张会话表为空。20:20 仅追加本次本机成功记录。保留在同盘受限目录，不代表完成异盘备份、自动调度、整机恢复、RPO 或 RTO 验收。 |
| 财经 | 20:53 Worker 独立进程用原有只读入口核对同花顺、Tushare 和长桥，三者完整解密并通过字段检查。没有启停消费者、写入加载标志或调用供应商。设置接口与 POC-07 共用财经凭据字段核对逻辑。缺证据时显示未知，损坏只影响对应来源。本机可读取不能证明正式接入、持续加载或供应商授权。 |
| 服务回归 | 后端目录 `python -B -m pytest -q --tb=short tests/test_notice_{archive,contract,read,live,storage}.py tests/test_openapi_contract.py tests/test_entrypoint_imports.py tests/test_session_api.py ../poc/POC-07/test_managed_credentials.py`，135 项通过，退出 0。保留 Starlette 测试客户端旧接口警告。受影响 10 个 Python 文件通过 Ruff 格式、规则和 mypy 检查。 |
| 临时数据库 | 用 `scripts/test_m1_pipeline.sh` 的 PG17 隔离引导，单独运行 `pytest -m integration` 的服务管理与系统设置 2 项、加载轮换 1 项和尾音 2 项，均通过。将尾音用例加入 `bash scripts/test_m1_pipeline.sh --business-notices` 后 21 项通过，退出 0。首次测试尝试修改合成历史版本被不可变约束拒绝，改为追加版本和保存点，未放宽任何约束。 |
| 页面 | `pnpm --dir apps/web exec vitest run --maxWorkers=1` 103 个文件、1,612 项通过，退出 0。模拟 DOM 仍有媒体方法未实现提示。Chrome 合成回归首轮发现 320 像素宽度的保存操作移出视口，修改后同一组 1440、768、390、320 像素全部通过。另测输入清除、会话过期拒写、查看不标已读、旧链接定位、弹框还焦和已保存未加载。 |

以上时间均为北京时间。实际开发和测试未发起模型请求。未记录到开发工具 Token 用量。各任务原有前置和正式验收门槛保留。

## 上线和登录验收

- 后端与契约 `4ebe86e5`，页面和交互回归 `a5965f15`，部署候选 `317d3004`，合入远端 master `08a47af3`。本轮 33 个文件，原有其他改动保持独立。按交付树执行 `scripts/validate_final_design.py` 检查 334 项确认范围和 73 个任务。Web 的 `pnpm lint`、`typecheck`、`format:check`、`api:check`、`docs:sync`、`docs:check`、`build` 退出 0。首次 ESLint 提示组件文件混合导出，已提取至共用查询并复查。Vite 保留大包提示。
- `bash apps/web/scripts/check_ui.sh` 14 组全过，退出 0。提交树构建与受测构建的 51 个非映射文件逐项一致。真实写入仅限手动备份登记与两份独立核听笔记和审计，浏览器只提交本机登录。没有调整真实密钥、来源、服务参数，未发起平台授权、供应商请求、付费重跑或媒体清理。
- 持发布锁逐服务执行主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service <服务>`。首次检查发现并行 Worker 已切换，停止旧计划，核对其发布清单与实例后更新基线。21:01 新 Worker 的只读进程再次核对三家财经凭据通过。未切换任何 Worker。
- 按实际挂载叠加，API 只替换服务管理、服务运行配置、系统概况和契约。调度器只替换归档提醒检查并加入核听证据核对。保留在用镜像、依赖、其他源码、运行环境、网络和数据卷。断网容器校验两个入口导入。仅对指定服务执行 `up -d --no-deps --no-build --pull never --wait`。Web 保留旧静态资源，核对 51 个资源和 17 个页面入口。未登录的三个设置接口均返回 401 且禁止缓存。
- 21:02:25 API、21:03:28 调度器、21:05:24 Web 分别验证通过。每次切换前后均无受保护对象，核对其余 8 实例不变。三次合计 6 个非目标实例保持原样。录制器 `a28314ac2600` 启动时间 14:24:03，重启 0、挂载未变。没有直播中的切换样本。发布及逐服务回退摘要仅保存在本机 `data/releases/settings-repair-317d3004`。没有迁移。回退按相同锁和门禁逆序操作，保留核听笔记、原始历史与备份。
- 21:04:24 已按原始登记、摘要和冻结状态验证后以同一个事务追加两份独立笔记及对应审计。21:04:33 自然巡检解除两条核听提醒，核实两场原始登记终点不变。两段可核听时长分别为 7.593 和 10.217 秒，残留 163 和 41 毫秒未核实。未将提醒标为已读。未将核听计入转写覆盖率或自动补偿验收。
- 21:06:34 至 21:06:56，独立临时 Chrome 只访问本机 127.0.0.1:8080，禁用凭据交互。首次验收使用旧的独立标签定位录制盘，已按完整的录制盘与容量链接重新核验。1440 × 900 与 390 × 844 均通过以下八个分区，合计 16 项。最终一次仅一次本机登录提交，无业务提交、外发请求或页面错误。登录后的巡检快照未解除为 0。抖音本人验证留给用户。

| 分区 | 登录核对 |
|---|---|
| 系统概况 | 录制、今日结算、磁盘与备份同屏。4 项加载一致，2 项选用的财经凭据本机可读。两档均直接打开 3 个空白凭据表单和 3 个参数表单，关闭后焦点返回，展开来源核对当前选择，地址始终不变。 |
| 密钥与服务 | 三家财经凭据均只返回状态与版本，当前 A 股来源匹配。查看接口、计费和密钥影响，不回显旧值。 |
| 运行配置 | 三项参数与后台共享加载版本一致，编辑器和只读运行规则可打开。 |
| 平台授权 | 分平台只读检查监控范围、扫码记录及场次筛选，未操作授权。 |
| 运行健康 | 重新核对本机四类信息，切换已解除与未解除筛选。 |
| 用量与费用 | 今日与本月、精度、按日 14 组、明细与单笔计价，待核实费用为空。 |
| 存储与备份 | 空间正常、媒体登记可查、最近备份同盘和隔离验证说明可见。清理预览停在选场，未恢复线上数据。 |
| 安全与设备 | 当前会话、匿名其他会话数量和最近配置变更一致，未退出或撤销设备。 |

本轮 M1-06、M1-09、M0-F04 只登记已验部分。后续 M3-03 的真实财经调用、M5 的自动异盘保护与完整业务恢复、自然直播连续性独立待验。真实密钥轮换、参数发布和历史补转写不在这次登录验收内。
