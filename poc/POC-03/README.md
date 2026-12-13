# POC-03 B站与抖音授权及采集能力验证

本目录只实现 POC-03。阶段A为离线 Fake/契约准备；阶段B真实平台验证必须取得用户对账号、内容范围、请求次数、并发、媒体字节和测试时长的明确授权。

## 当前范围

- 阶段A：独立 Python/Playwright 容器、PlatformAdapter 候选接口、授权状态机、Fake 错误分类、限频、游标屏障、链接安全解析和能力矩阵。
- 阶段B：在用户明确授权范围内完成两平台真实扫码、AES-GCM Storage State、新容器恢复、目标身份和有限作品探测。
- 阶段B1：新增 SQLite 原子预请求预算守卫、Playwright/HTTP/媒体适配器、Fail Closed 和容器重启持久额度验证；全部使用本地合成服务。
- 阶段B未完成：直播媒体录制、图文/文章/分P/字幕、真实 Cookie 失效、权限不足和请求预算门禁。POC-03 不得标记 PASSED。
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
export POC03_AUTHORIZATION_ID=explicit-user-approved-id
./scripts/poc03_stage_b_run.sh login bilibili TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR
./scripts/poc03_stage_b_run.sh resume bilibili TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR
./scripts/poc03_stage_b_run.sh publications douyin TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR
./scripts/poc03_stage_b_run.sh live-capture bilibili LIVE_URL CREDENTIAL_ID OUTPUT_DIR STATE_DIR MEDIA_DIR
./scripts/poc03_stage_b_run.sh bilibili-live-probe bilibili LIVE_URL CREDENTIAL_ID OUTPUT_DIR STATE_DIR MEDIA_DIR
```

`POC03_DETACH=1` 可让扫码流程在后台等待；二维码只在本地输出目录短暂存在，匹配成功后由程序删除。

预算授权必须在真实请求前由用户审批并离线创建；执行器不会自动创建或扩容：

```bash
python -m finintel_poc03.budget_cli create \
  --db STATE_DIR/budget/request-budget.sqlite3 \
  --authorization-id explicit-user-approved-id \
  --approval-reference approval-record-id \
  --allowed-origin https://example-authority.invalid \
  --valid-from UNIX_FROM --valid-until UNIX_UNTIL \
  --total-request-limit N --media-byte-limit N
```

业务 API、登录 origin 和分类额度必须在真实复测计划中明确；未知分类和网络通道默认拒绝。

## 参考代码门禁

`fixtures/references.yaml` 固化 POC-00 的三个 reference commit 与复用门禁。`douyin-monitor` 无 LICENSE，禁止复制源码；`bili-video` 仅参考逻辑，不复制依赖或写操作；`DouyinLiveRecorder` 仅参考逻辑，禁止采用关闭 TLS、硬编码 Cookie 和 shell 字符串。

## 真实阶段结果

用户已确认 [真实授权清单](../../docs/development/poc/POC-03/real-authorization-checklist.md)。阶段B实机结果见：

- [阶段B实施结果](../../docs/development/poc/POC-03/evidence/stage-b/stage-b-summary.json)
- [B站能力矩阵](../../docs/development/poc/POC-03/evidence/stage-b/matrices/bilibili.capability-matrix.md)
- [抖音能力矩阵](../../docs/development/poc/POC-03/evidence/stage-b/matrices/douyin.capability-matrix.md)

当前：CAP-01、CAP-02、CAP-07、CAP-11 为 `PARTIAL_PASS`，AT-018 为 `NOT_TESTED`，两平台请求预算门禁为 `FAIL`。

Stage B1 只在本地验证请求预算组件，不改变上述真实平台结论。结果见
`docs/development/poc/POC-03/stage-b1-report.md`、正式 ADR-015 和 Stage B2/B3
复测授权清单。真实平台复测保持 `BLOCKED_AWAITING_NEW_EXPLICIT_AUTHORIZATION`。

真实测试前补充门禁覆盖隐藏重试、逐跳重定向、跨域凭证隔离、浏览器后台网络、
FFmpeg 出口约束、Range、并发媒体和在途撤销/过期。Stage B2、B3 使用彼此独立的授权：

- `docs/development/poc/POC-03/stage-b2-authorization-checklist.md`
- `docs/development/poc/POC-03/stage-b3-authorization-checklist.md`

内容列表、详情、分页和图文/文章候选接口及许可证门禁见
`docs/development/poc/POC-03/evidence/stage-b2/capture-interface-reference.md`；
这些是 POC 候选契约，不代表 M1/M2 已实现或平台 API 已稳定兼容。

用户补充的真实页面截图进一步确认：B站投稿页存在 104 条图文，抖音主页存在文章和图文卡片，
两个目标直播间当前均未直播/未开播。截图只证明 UI 和离线状态，不替代自动解析与媒体录制。

阶段B2最终直播结果：B站 `7777` 页面为推广态，但官方 `getRoomPlayInfo`
返回 `live_status=1` 及 HTTP-FLV/HLS 描述；真实媒体 CDN 未获预算授权，
媒体捕获保持 `BLOCKED`。抖音 `352031498645` 返回真实 H.264/AAC FLV，
受 20 MiB 安全上限截断捕获，`PARTIAL_PASS`。
