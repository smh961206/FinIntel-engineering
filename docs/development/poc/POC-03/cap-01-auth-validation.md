# CAP-01 双平台授权验收执行手册

- 当前状态：`PASS / ACTIVE_REVOCATION_AND_REAUTH_SCOPE`
- 执行代码：`stage_b2.py --mode auth`
- 离线测试：`107 passed, 5 skipped, 15 subtests passed`
- 真实验证：两平台 Web 会话撤销、旧状态阻断、重新扫码恢复均通过
- 未单独验证：自然计时到期
- 403 边界：ADR-032 确认业务只处理公开目标，真实 403 不作为门槛，失败关闭由离线测试保证

## 验收目标

验证 B站和抖音均满足：

1. 用户主动扫码登录；
2. 官方接口确认登录身份；
3. Storage State 使用 AES-256-GCM 加密，Cookie 不进入日志、Git 或聊天；
4. 新容器可以恢复并重新验证身份；
5. 平台会话过期或被撤销后返回 `AUTH_EXPIRED`；
6. 授权失效时直播状态保持 `UNKNOWN`，不得误判 `OFFLINE`；
7. 403 等权限不足由离线测试映射为 `PERMISSION_DENIED`，真实平台不构造受限目标；
8. 重新扫码生成新状态后可恢复访问；
9. 旧状态不能覆盖重新授权后的新状态；
10. 证据、日志和能力矩阵逐项记录。

## 当前状态

已通过离线与真实正常路径：

- 两平台真实扫码；
- 加密 Storage State；
- 新容器恢复并校验登录身份；
- 两平台平台侧 Web 会话撤销、失效阻断和重新扫码恢复；
- 认证预检与 `AUTH_EXPIRED/PERMISSION_DENIED` 离线测试；
- 登录凭证与目标账号分离；
- 日志中未出现 Cookie 或密钥。

不属于 POC-03 当前完成门槛：

- 自然计时到期（主动撤销已验证同一 `AUTH_EXPIRED` 失败路径）；
- 正式 M1 credential revision/CAS 和数据库并发防覆盖证据。

收口结论：主动撤销、失效阻断、重新扫码恢复和 POC 会话复用证据已满足 CAP-01 的
`ACTIVE_REVOCATION_AND_REAUTH_SCOPE`，POC-03 记为 `PASS`；自然过期与正式 CAS 在
M1-01 继续验证。

## 推荐测试身份

优先使用两个独立、可撤销的测试账号，分别用于 B站和抖音。测试完成后只撤销 Web 会话，
不修改主账号密码、不清空全部设备、不注销账号。

如不使用独立账号，必须由用户明确授权，在本人账号的“登录设备管理”中仅移除测试浏览器
会话。

## 执行顺序

### 0. 自动复用与按需扫码

Stage B2/B3 执行器默认先读取 `state-dir` 中同一平台、同一 `credential-id` 的加密状态并调用
官方接口校验：

- `VALID`：直接复用，不生成二维码；
- `AUTH_EXPIRED`、状态缺失或密文无法解密：进入一次扫码授权；
- `NETWORK_ERROR`、`PERMISSION_DENIED` 等非过期错误：保留状态并失败，不要求扫码；
- 新扫码结果只在完整成功后原子替换旧密文；旧密文不能覆盖新状态。

同一凭证的检查与扫码使用文件锁串行化。B2/B3 数据命令默认自动执行该流程，
`POC03_AUTO_LOGIN=0` 可关闭，`POC03_LOGIN_TIMEOUT` 控制扫码等待秒数。

### 1. 显式授权检查（可选）

```bash
POC03_DETACH=1 \
POC03_IMAGE=<verified-image> \
scripts/poc03_stage_b3_login.sh \
  bilibili <test-profile-url> <credential-id> \
  <output-dir> <state-dir> <approval-reference>
```

抖音使用相同命令和对应目标 URL。

若已有有效状态，该命令只输出 `auth_source=STORED` 并立即结束；只有状态不可用时才输出
`WAITING_FOR_QR_SCAN` 并等待用户扫码。

### 2. 有效状态预检

```bash
POC03_APPROVAL_REFERENCE=<approval-reference> \
POC03_IMAGE=<verified-image> \
scripts/poc03_stage_b2_run.sh auth \
  <platform> <target-url> <credential-id> \
  <auth-output-dir> <state-dir> <media-dir>
```

预期：

- `status=VALID`
- `credential_usable=true`
- `live_provider_state=NOT_QUERIED`
- 无凭证值泄漏

### 3. 新容器恢复

再次运行 `auth`，但使用全新输出目录。预期得到相同有效身份。该步骤证明加密状态可跨容器
恢复。

### 4. 平台侧撤销

用户在手机 App 的登录设备管理中只移除本次测试 Web 会话。不得使用密码修改、全设备退出或
账号注销作为替代。

### 5. 旧状态失效检查

使用撤销前的旧状态再次运行 `auth`。预期：

- `status=AUTH_EXPIRED`
- `credential_usable=false`
- `requires_rescan=true`
- `live_provider_state=UNKNOWN`
- 不发起作品、媒体或录制请求

随后运行一次 `bind`，仍应得到 `AUTH_EXPIRED` 和 `provider_state=UNKNOWN`，不得返回
`OFFLINE`。

ADR-032 不要求构造无权内容或真实 403。离线测试必须证明
`status=PERMISSION_DENIED`、`permission_review=true`、不触发扫码、不判下播且不覆盖旧密文。

### 6. 重新扫码

使用同一 credential ID 重新扫码。预期生成新加密状态，`auth` 返回 `VALID`。

旧状态不得覆盖新状态。最小验证方法是保留旧密文副本，在重授权后拒绝恢复和保存旧状态；
M1 正式实现使用 credential revision/CAS。

### 7. 证据

每个平台保留：

- `login-result.json`
- `valid-auth-check.json`
- `restart-auth-check.json`
- `revoked-auth-check.json`
- `revoked-binding-result.json`
- `reauth-result.json`
- `stale-state-rejection.json`（M1 正式实现）
- `secret-scan-result.txt`
- 更新后的能力矩阵

## 通过条件

所有输出只包含状态、时间、身份标签、请求 ID 和错误码，不包含 Cookie、二维码、密钥或
带签名 URL。上述 POC 范围证据已齐备，因此 CAP-01 为 `PASS`；产品级并发和自然到期
仍由 M1-01 追踪。
