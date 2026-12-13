# POC-03 B站及抖音授权与采集能力验证报告

- 任务：POC-03
- 日期：2026-12-13
- 归档前 HEAD：`6ff7dd2`（保留并行 M0 工作树改动；POC-03 不修改 M0 代码）
- 关联架构：ARCH-10、15～23、28、67、71～73、76、78、80、81、83
- 关联验收：CAP-01、CAP-02、CAP-07、CAP-11、AT-018
- 阶段A：离线 Fake、Adapter 契约、安全状态机、限频、游标、能力矩阵和容器环境
- 阶段B：真实授权、真实登录/采集、真实请求耗时和平台版本均未执行

POC-03 当前状态为 **BLOCKED（等待显式平台授权）**。阶段A离线准备通过，但真实平台能力没有 PASS 证据。

## 1. 授权边界

用户尚未提供阶段B所需的：

- 允许测试的平台；
- 账号由用户本人控制并允许主动扫码；
- 允许访问的博主、直播间、作品或时间段；
- 最大请求数、并发、测试时长及媒体下载字节；
- 测试数据保存和删除策略。

阶段A没有访问 B站或抖音网络、没有打开官方登录页、没有读取 Cookie/API Key，也没有调用付费 AI。

## 2. 阶段A结果

独立容器在 linux/arm64、UID/GID `10001:10001`、只读根、`network=none`、`cap-drop=ALL`、`no-new-privileges` 条件下运行。测试镜像为 `sha256:5dbda712...ae85cb5`；Playwright 1.66.0 启动 Chromium `160.0.8195.19`，sandbox 保持启用，只加载容器内静态 HTML。

| 检查 | 结果 |
|---|---|
| Ruff / format | PASS |
| mypy strict | PASS |
| pytest | 25 passed、11 subtests passed |
| 两平台 Fake Adapter 契约 | PASS（仅 Fake） |
| 授权状态机、QR过期、Cookie失效映射 | PASS（仅离线） |
| AES-256-GCM Storage State | PASS（仅 Fake state，密文/0600/AAD/无明文） |
| 错误分类/Retry-After/指数退避 | PASS（仅 Fake） |
| 独立平台限频 | PASS（仅 Fake clock） |
| 分页、增量、置顶、失败不推进游标 | PASS（仅 Fake page） |
| 链接 HTTPS/域名/userinfo/端口/IP/短链分类 | PASS（仅离线；短链未解析） |
| Chromium sandbox | PASS |
| 真实平台请求 | NOT_TESTED |

Fake 契约耗时约 B站 `0.35ms`、抖音 `0.13ms`，仅表示本地函数调用，不是平台请求耗时。

## 3. 独立能力矩阵

### B站

| 状态 | 数量 |
|---|---:|
| PASS | 0 |
| PARTIAL_PASS | 2（Storage State 离线实现、CAP-11 离线安全子集） |
| BLOCKED | 12 |
| FAIL | 0 |
| NOT_TESTED | 1（真实请求耗时/平台版本） |

### 抖音

| 状态 | 数量 |
|---|---:|
| PASS | 0 |
| PARTIAL_PASS | 2（Storage State 离线实现、CAP-11 离线安全子集） |
| BLOCKED | 11 |
| FAIL | 0 |
| NOT_TESTED | 2（真实请求耗时/平台版本、文章/分P/字幕未知能力） |

真实能力平台版本统一记录为 `UNKNOWN_PENDING_STAGE_B`。完整矩阵见：

- `evidence/bilibili.capability-matrix.json`
- `evidence/bilibili.capability-matrix.md`
- `evidence/douyin.capability-matrix.json`
- `evidence/douyin.capability-matrix.md`

## 4. Adapter 候选接口

两平台分别实现 `PlatformAdapter` 候选：

- `capabilities`
- `check_auth`
- `resolve_creator`
- `get_live_status`
- `resolve_live_media`
- `list_publications`
- `get_publication`
- `resolve_publication_media`

Fake Transport 只返回显式合成 DTO，并记录 operation、参数和本地耗时。媒体 access reference 使用 `secret-ref://` 或内部 SecureStr，不在 `repr` 中显示。平台错误统一为 AUTH_EXPIRED、PERMISSION_DENIED、RATE_LIMITED、NETWORK_ERROR、PLATFORM_UNAVAILABLE、CONTENT_DELETED、MEDIA_EXPIRED、UNSUPPORTED_FEATURE、SCHEMA_CHANGED。

`AUTH_EXPIRED` 映射为需要重新扫码，直播状态保持 UNKNOWN；认证/限流/网络错误不会被映射为 OFFLINE。

## 5. 安全与参考资料

- `douyin-monitor` 无 LICENSE 文件，门禁 `blocked`，禁止复制源码和依赖。
- `bili-video` 只参考逻辑，不复制生产依赖、SQLite 持久化或自动关注等写操作。
- `DouyinLiveRecorder` 只参考逻辑，不采用关闭 TLS、硬编码 Cookie 或 shell 字符串。
- 三个参考仓库 commit、license 和阻断项见 `evidence/reference-audit.json`。
- 本任务没有引入任何三个仓库源码或依赖。

## 6. 验收状态

| ID | 状态 | 说明 |
|---|---|---|
| CAP-01 | **BLOCKED** | 离线授权状态机 PASS；真实官方登录页、二维码、Storage State恢复和身份校验未授权 |
| CAP-02 | **BLOCKED** | Fake LIVE/OFFLINE/UNKNOWN 映射 PASS；真实直播状态、耗时和误判率未测试 |
| CAP-07 | **BLOCKED** | Fake分页/置顶/增量/失败游标屏障 PASS；真实分页、历史回填、文章/分P/短链未测试 |
| CAP-11 | **PARTIAL_PASS** | 离线链接策略、Cryptography、SecretStr、无平台写接口、Chromium sandbox通过；真实凭证和权限仍未验证 |
| AT-018 | **BLOCKED** | Fake Cookie失效状态机 PASS；真实 Cookie失效、重新扫码和平台响应未测试 |

Fake 结果只验证本地接口和错误路径，不替代任何真实平台能力。

## 7. 阶段B执行前请求

需要用户明确确认 [真实授权清单](real-authorization-checklist.md) 中的平台、账号归属、内容范围、请求上限、媒体字节、测试时长和留存策略。确认后也只能设置更严格频率，不能绕过验证码、访问限制或 DRM。

阶段B需分别验证：

- 官方登录页和完成识别的二维码流程；
- 加密 Storage State 及浏览器/容器重启恢复；
- Cookie 失效、权限不足与网络错误分类；
- 博主身份、直播状态及授权媒体；
- ADR-013 单上游 6 秒 TS Spool 的实际协议兼容；
- 视频、图文、文章、文字动态、分P和字幕；
- 历史分页、增量游标、置顶、短链和链接导入；
- 每项真实请求耗时、平台版本和限制。

## 8. 复现与清理

```bash
./scripts/poc03_offline_check.sh /tmp/finintel-poc03-stage-a
./scripts/poc03_code_checks.sh
```

输出目录保存容器 summary、两平台矩阵、pytest/Ruff/mypy原始输出、reference audit 和浏览器 smoke。容器通过网络无连接、只读根和 tmpfs 运行；完成后脚本删除容器。没有数据库迁移或生产数据变更，回滚为撤销本任务提交。

## 9. 证据索引

- `evidence/stage-a-summary.json`
- `evidence/container-summary.json`
- `evidence/offline-contract-results.json`
- `evidence/browser-smoke.json`
- `evidence/reference-audit.json`
- `evidence/image-environment.json`
- `evidence/real-authorization-blocker.json`
- `evidence/pytest.txt`、`ruff.txt`、`ruff-format.txt`、`mypy.txt`
- `evidence/host-code-checks.txt`、`contract-regression.txt`、`commands.txt`
- `evidence/security-scan.txt`
- 两平台 JSON/Markdown 能力矩阵
- `real-authorization-checklist.md`
- `evidence/MANIFEST.sha256`
