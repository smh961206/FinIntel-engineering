# M1-04、M1-06、M1-11 直播进度首开与费用读取

## 2026-12-29 问题与调研

UI-038、UI-042、UI-014。用户确认处理进度首开、重复刷新、费用读取和耗时观察。目标为点击后 300 ms 内先看到同场已有进度，普通负载下最新明细 1 秒内刷新。分开记录浏览器、服务端及真实上线证据。

21:48 本机 API 出现三次登录校验取连接超时（5+3、5 秒）及一次场景费用查询超时。没有单次请求关联证据。21:58 累计外部服务读取 219 次、496.54 秒；直播详情 102 次、140.54 秒，详情名额等待共 1.53 秒。只读 PG17 执行计划中场景统计 25,206 行输入、7 组结果，226.5 ms，临时写入 3,250 块。服务活动 133.0 ms，日月结算 54.5 ms。直播中任务事件会刷新全局快照、外部服务及账单，录制事件也会更新详情。

本轮 GitHub 检索 query、sqlalchemy，限定官方组织、排除归档，比较接连事件遇到慢读取和数据库连接用尽。两个项目均有[前端发布](https://github.com/TanStack/query/releases)和[后端发布](https://github.com/sqlalchemy/sqlalchemy/releases)维护记录，所读标签用于核对机制，兼容性按本地锁定版本回归。

- TanStack Query @tanstack/react-query@5.90.5 的[读取实现](https://github.com/TanStack/query/blob/@tanstack/react-query@5.90.5/packages/query-core/src/query.ts#L398-L407)和[取消测试](https://github.com/TanStack/query/blob/@tanstack/react-query@5.90.5/packages/query-core/src/__tests__/queryClient.test.tsx#L1541-L1587)显示有缓存的重读可能取消前一个请求。复用当前 Promise 可少发请求，但须在完成后补读等待期间的事件，沿用本地任务列表的合并逻辑。
- SQLAlchemy rel_2_0_44 的[队列池](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_0_44/lib/sqlalchemy/pool/impl.py#L151-L176)和[饱和测试](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_0_44/test/engine/test_pool.py#L1076-L1098)显示达到连接和溢出上限后等待超时。扩池会增加同时执行的重查询，延长超时会让页面等得更久。保留现有上限，优先在占用连接前合并读取、缩小费用排序输入，沿用心跳分段计时。

独立实现，不复制上游代码、不新增依赖。维持单用户、逐请求鉴权、只读快照、原账本口径和历史版本。未取得明细时只显示已有阶段，不提前推断完成、生成计数或恢复明细焦点。

## 实现与离线证据

- 弹窗先显示同场阶段和总结说明，只有任务组时显示已知数量。已有完整统计则保留原面板刷新。没有可用阶段时保留加载反馈。失权仍撤下数据。明细到达后再定位任务入口，不提前宣布处理结束。
- 直播详情、全局快照、外部服务和账单收到连续事件时，在途请求结束后仅补读一次。切到后台保留直播详情刷新，其他普通查询等恢复可见。单个 API 进程内，全局快照和服务概况分别串行，只合并还未取得名额的请求。已有快照不跨轮复用。每个请求单独鉴权，拒绝或失败不回退到其他用户或其他场次数据。
- 场景费用查询先提取标量再排序，保留同预留多条调整、调用去重、来源和币种。现场清零后，在同一只读事务交替执行原查询和候选各三次。原查询为 194.0、173.0、218.8 ms，候选为 162.2、136.9、272.8 ms。7 组序列化结果逐字段一致，候选执行计划临时写入为 0 块。小样本中位改善，单次最慢值仍有波动。
- 沿用 API 容器的 `/tmp/finintel-activity.json`。用 `scripts/runtime_baseline.py` 的同进程差值核对 `api.getlive`、`api.getexternalservices`、`api.getsnapshot` 的响应头等待，异常退出也计入。核对 `progress.queue`、`services.queue`、`snapshot.queue` 的应用排队，`auth.connection`、`progress.connection`、`services.connection` 的取连接时间（含连接检查与初始化），以及 `services.activity`、`services.settlements`、`services.scenes` 的统计耗时。按 calls、us、errors 和 ge_300ms、ge_1000ms、ge_5000ms 累计阈值看慢请求。未出现的阈值不写入。按操作汇总，不能关联单个请求，不记录业务参数。

### 回归

- Web 目录执行 `pnpm exec vitest run --maxWorkers=1 src/sse/{events.test.ts,queryRefresh.test.tsx} src/pages/{LivePage,taskNoticeReturn,live/LiveProcessing.partial,live/ProgressPanel}.test.tsx` 175 项通过。补充基础请求在途时打开的用例后，定向复测首开两项通过。ESLint、Prettier、类型检查和 Vite 构建通过，保留分块体积提示。
- `FININTEL_UI_BUNDLE=<临时包> backend/.venv/bin/python -B apps/web/scripts/test_processing_browser.py` 在 1440、768、390、320 浅色和 1190 深色下，点击后暂扣明细，已有进度首次布局分别为 21.7、22.5、18.2、17.5、19.8 ms。放行后核对五阶段、任务关联、跨页返回和焦点，退出 0。均为隔离 Chrome 合成数据。
- 后端改动文件 Ruff、mypy 通过。后端目录执行 `PYTHONPATH=src:tests .venv/bin/python -m pytest -q tests/test_queued_read.py tests/test_main.py tests/test_runtime_cost.py ../scripts/test_runtime_baseline.py ../scripts/test_runtime_watch.py` 52 项通过，`tests/test_session_api.py` 7 项通过。录制保护清零后执行 `bash scripts/test_m1_pipeline.sh --system-budget` 临时 PG17 两项通过，覆盖同一预留四条流水、零值及负调整。
- 无迁移，无新依赖。回退按实际版本重新持锁和检查录制保护，逐项恢复 Web 和 API 只读挂载。自然实播高负载、移动真机及长期分位待验。

- M1-11 直播监控行移除可见的“监控设置”文字，保留昵称、平台徽标、账号定位链接和无障碍说明。含监控行的 Web 最终七文件 Vitest 回归 208 项通过，类型检查、ESLint 和构建通过。

## 2026-12-29 发布和本机验收

- 代码提交 `08d649ee`、`2ded0886`。在 finintel-demo 持锁按原运行清单发布，API 只叠加本次 7 个 Python 文件，Web 用隔离构建并保留原静态资源。既有的三个阅读页签去提示修改 `74e7f36d` 已包含。未打入并行工作区改动。现场回执位于 `data/releases/progress-latency-2ded0886/{api,web}.verified.json`，同目录保留逐服务回退配置和哈希。
- 22:18～22:19 分别执行主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service api` 和 `--service web`，准备、切换前和切换后均无受保护对象。使用 Compose `up -d --no-deps --no-build --pull never --wait` 逐项切换。API 为 `dec42065467d`，Web 为 `c464ba1b87cc`。各自核对其余 8 个实例未变，录制器 `a28314ac2600` 启动时间和挂载未变，重启 0。API 350 和 Web 2035 个文件与清单一致，接口契约未变，健康通过。51 份静态资源、10 条页面路由和 3 条未登录受保护请求通过。未切换 Worker 或录制器。
- 在独立临时 Chrome 登录本机已发布版本，打开 21:41 的 B 站场次。每次重新加载页面，以点击「AI 处理进度」到下一可见阶段布局帧、包含概况与五阶段明细的布局帧计时。三个首帧均显示已有进度，明细均由实际请求返回。6 行监控列表未见常驻「监控设置」文字且各链接保留账号定位。仅登录、退出临时会话，未提交业务写入。浏览器脚本退出 0。

| 次数 | 已有进度 ms | 明细请求 ms | 点击至完整明细 ms |
| --- | ---: | ---: | ---: |
| 1 | 21.5 | 436 | 482.2 |
| 2 | 22.5 | 226 | 264.2 |
| 3 | 23.4 | 184 | 217.7 |

- 发布后 API 心跳已有 8 次直播读取，进度排队总计 169 微秒，取连接总计 17,924 微秒，直播读取未出现 1 秒阈值计数。6 次外部服务概况中有 1 次达到 1 秒，场景费用阶段累计 1,056,492 微秒。均为进程累计值，不能逐一归因到上述三次点击。当前样本符合目标，持续直播中的高并发和长期分位仍待自然样本核对。
