# POC-03 B站与抖音授权及采集能力验证

本目录只实现 POC-03。阶段A为离线 Fake/契约准备；阶段B真实平台验证必须取得用户对平台、
账号、内容范围、测试时长和媒体处置的一份共同授权。ADR-015 于 2026-12-14 修订，平台采集
不设请求次数、媒体字节预算或 CDN 主机白名单，Stage B2/B3 不重复授权。

## 当前范围

- 阶段A：独立 Python/Playwright 容器、PlatformAdapter 候选接口、授权状态机、Fake 错误分类、限频、游标屏障、链接安全解析和能力矩阵。
- 阶段B：在用户明确授权范围内完成两平台真实扫码、AES-GCM Storage State、新容器恢复、目标身份和有限作品探测。
- 阶段B1（历史）：曾实现 SQLite 原子预请求预算守卫和媒体主机白名单，并完成本地合成门禁；该实现保留为历史测试，不再作为平台采集运行门槛。
- 阶段B历史遗留：直播媒体录制、图文/文章/分P/字幕、真实 Cookie 失效和权限不足验证；
  已由共同授权信封允许复测，实际通过前 POC-03 不得标记 PASSED。
- 不会实现：M1/M2 业务模块、平台写操作（关注/评论/点赞/投币/收藏）、验证码绕过、DRM/访问限制绕过、真实付费 AI。

## 可复现执行

```bash
./scripts/poc03_offline_check.sh /tmp/finintel-poc03-stage-a
./scripts/poc03_stage_b_security_gate.sh /tmp/finintel-poc03-stage-b-security
./scripts/poc03_stage_b1_budget_container_gate.sh /tmp/finintel-poc03-stage-b1-container
```

脚本构建由固定 Playwright 基础镜像 digest 派生的独立镜像，并在：

- 非 root UID/GID `10001:10001`
- 只读根文件系统
- `cap-drop=ALL`
- `no-new-privileges`
- 无网络
- Chromium sandbox 保持启用

条件下运行 Ruff、mypy、pytest、两个平台 Fake 契约、能力矩阵、参考资料门禁和 Chromium本地内容 smoke。

安全门禁会构建 linux/arm64 测试镜像并运行 Docker Scout；仅当 High 和 Critical 均为 0 时才允许真实授权测试。

真实页面执行器使用参数数组启动固定容器命令，不拼接 Shell 命令：

```bash
# 新 Stage B2 直播发现/录制：无请求预算和主机白名单
export POC03_APPROVAL_REFERENCE=explicit-user-approval-record
./scripts/poc03_stage_b2_run.sh discover bilibili TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR MEDIA_DIR LIVE_URL

# 历史 Stage B 登录/作品路径仍依赖旧的预算守卫，仅用于复现，不作为新授权门槛
export POC03_AUTHORIZATION_ID=historical-budget-fixture
./scripts/poc03_stage_b_run.sh login bilibili TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR
```

`POC03_DETACH=1` 可让扫码流程在后台等待；二维码只在本地输出目录短暂存在，匹配成功后由程序删除。

Stage B2/B3 新执行器只要求一份共同授权信封的批准引用用于审计关联，不创建预算数据库，
不要求逐域名审批或两阶段重复授权。
请求数、请求分类、主机和媒体字节仍可记录为非阻断遥测。旧的 `budget_cli` 和 SQLite 证据只用于
复现 Stage B1 历史结论。

## 参考代码门禁

`fixtures/references.yaml` 固化 POC-00 的三个 reference commit 与复用门禁。`douyin-monitor` 无 LICENSE，禁止复制源码；`bili-video` 仅参考逻辑，不复制依赖或写操作；`DouyinLiveRecorder` 仅参考逻辑，禁止采用关闭 TLS、硬编码 Cookie 和 shell 字符串。

## 真实阶段结果

用户已确认 [真实授权清单](../../docs/development/poc/POC-03/real-authorization-checklist.md)。阶段B实机结果见：

- [阶段B实施结果](../../docs/development/poc/POC-03/evidence/stage-b/stage-b-summary.json)
- [B站能力矩阵](../../docs/development/poc/POC-03/evidence/stage-b/matrices/bilibili.capability-matrix.md)
- [抖音能力矩阵](../../docs/development/poc/POC-03/evidence/stage-b/matrices/douyin.capability-matrix.md)

当前：CAP-01、CAP-02、CAP-07、CAP-11 为 `PARTIAL_PASS`，AT-018 为 `NOT_TESTED`。历史
Stage B 的 `777/300`、`574/300` 预算统计保留为证据，但 ADR-015 修订后不再作为通过/失败门槛。

Stage B1 只在本地验证历史请求预算组件，不改变上述真实平台结论。结果见
`docs/development/poc/POC-03/stage-b1-report.md`、正式 ADR-015 和 Stage B2/B3
复测授权清单。Stage B2/B3 已由 `poc03-common-20261214-01` 授权，有效截止
`2026-12-14T06:24:08+08:00`；实际复测结果出来前仍保持 `IN_PROGRESS`。

真实测试前继续覆盖公共地址校验、DNS rebinding、逐跳重定向、跨主机凭证隔离、浏览器
后台网络、FFmpeg loopback 中继、超时、并发媒体、录制时长和在途取消。Stage B2、B3
共用一份授权信封：

- `docs/development/poc/POC-03/real-authorization-checklist-stage-b2-b3.md`

内容列表、详情、分页和图文/文章候选接口及许可证门禁见
`docs/development/poc/POC-03/evidence/stage-b2/capture-interface-reference.md`；
这些是 POC 候选契约，不代表 M1/M2 已实现或平台 API 已稳定兼容。

用户补充的真实页面截图进一步确认：B站投稿页存在 104 条图文，抖音主页存在文章和图文卡片，
两个目标直播间当前均未直播/未开播。截图只证明 UI 和离线状态，不替代自动解析与媒体录制。

历史阶段B2直播结果：B站 `7777` 页面为推广态，但官方 `getRoomPlayInfo`
返回 `live_status=1` 及 HTTP-FLV/HLS 描述；当时媒体 CDN 未通过白名单，媒体捕获保持
`BLOCKED`。抖音 `352031498645` 返回真实 H.264/AAC FLV，并受当时 20 MiB 上限截断捕获，
`PARTIAL_PASS`。ADR-015 修订后需要重新运行受控样本，不能把历史截断样本当作完整录制通过。
