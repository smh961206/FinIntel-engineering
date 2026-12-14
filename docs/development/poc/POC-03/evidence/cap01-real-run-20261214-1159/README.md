# CAP-01 双平台授权真实复测

- 授权引用：`cap01-user-20261214-1159`
- 授权窗口：`2026-12-14T11:59:12+08:00` 至 `2026-12-14T12:59:12+08:00`
- 测试方式：用户本人账号，仅撤销本次测试 Web 会话
- 结论：**PASS（主动撤销、失效阻断和重新授权恢复范围）**

## 正常授权与恢复

### B站

- 官方二维码扫码成功。
- 登录账号身份：`股债汇三杀`（UID `260295435`），与被监控目标 UID `2137589551` 分离。
- AES-GCM Storage State 保存成功。
- 新容器恢复后 `auth` 预检 `VALID`。

### 抖音

- 官方二维码扫码成功。
- 目标主页身份：`李大霄`。
- AES-GCM Storage State 保存成功。
- 新容器恢复后必须观察到 `/aweme/v1/web/user/profile/self/` 的当前登录用户才判定
  `VALID`；该检查通过。

## 撤销与阻断

用户在两平台移动端设备管理中仅撤销本次测试 Web 会话，未修改密码、未退出全部设备、
未注销账号。

### B站

- `auth`：`AUTH_EXPIRED`
- `credential_usable=false`
- `requires_rescan=true`
- `live_provider_state=UNKNOWN`
- `bind`：`BLOCKED_OR_FAILED`，`provider_state=UNKNOWN`
- 未进入直播间、作品或媒体请求。

### 抖音

- 撤销后的旧 `sessionid` Cookie 可以残留，但无法观察到当前登录用户 `profile/self`。
- `auth`：`AUTH_EXPIRED`
- `credential_usable=false`
- `requires_rescan=true`
- `live_provider_state=UNKNOWN`
- `bind`：`BLOCKED_OR_FAILED`，`provider_state=UNKNOWN`
- 未进入作品或媒体请求。

## 重新授权

- B站重新扫码后 `auth=VALID`。
- 抖音重新扫码后 `auth=VALID`。
- 两平台均通过全新测试容器的加密状态恢复。

## 凭证检查

- Storage State 密文文件权限 `0600`。
- 密钥文件权限 `0600`，每个 32 bytes。
- 证据目录未发现二维码文件。
- 未发现 `SESSDATA=`、`sessionid=`、`Cookie:`、`Authorization:`、私钥或 `a_bogus=`。
- 所有证据标记 `credential_values_logged=false`。

## 范围说明

- 本次直接验证了平台侧用户撤销和重新授权。
- 自然计时到期没有额外等待，但撤销后的旧会话与过期会话进入同一 `AUTH_EXPIRED` 路径。
- 没有构造真实 403 权限拒绝目标；ADR-032 已确认业务只处理公开目标，因此该项不进入
  CAP-11/AT-018 真实验收，只保留离线失败关闭测试。
- 旧状态并发覆盖防护的 credential revision/CAS 属于 M1 正式实现，不在 POC 文件存储范围。
