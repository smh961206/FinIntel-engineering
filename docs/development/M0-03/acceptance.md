# M0-03 验收映射

| ID | 状态 | 证据 |
|---|---|---|
| DEP-02 | PASS | 空卷 Compose、migrate/recover、六服务 health、Web→API health；migrate/recover 分别失败时下游阻断 |
| DEP-03 | PASS | UID/GID 10001、只读根、cap-drop、tmpfs、loopback port、secret/卷权限；stop/start 与强制容器重建后数据保留 |
| SEC-01 | PASS | 仅 Web loopback；非法 Host 421；DB/API 不发布；forwarding headers 拒绝 |
| SEC-02 | PASS | Session digest、CSRF、Origin、Host、Argon2id、限速、过期、轮换、注销 |
| SEC-09 | PASS（scope） | Secret 不输出、异常脱敏、本地泄漏检查通过、完整镜像扫描通过；CI secret scan 配置保留但远端未运行 |

## 未覆盖

- linux/amd64
- 真实平台、AI、金融工具、付费调用
- 完整业务 REST、Task/Worker/Recovery
- 生产 TLS/远程访问

## M0-04 集成关闭项

- SSE 建立后的 Session logout、撤销与自然过期主动断流已通过。
- Task/Worker/Recovery 的 Fake 全链路已通过。
