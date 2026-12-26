# SEC / DEP 专项验收

执行状态见[进度](progress.yaml)与 [POC 矩阵](poc-matrix.md)。M0-01、M0-02 当时完成 arm64 依赖与镜像锁定、构建、冒烟、SBOM 和安全门禁。当时四个镜像扫描均为 0 Critical / 0 High，无例外或 VEX，PG17 验证了 owner、app、backup 隔离。上述结论只适用于对应版本。发布前需按实际镜像重新校验，双架构产品验收仍归 M5-03。

| ID | 可执行验收条件 |
|---|---|
| SEC-01 | 默认仅 127.0.0.1 发布，ADR-035 例外仅增加指定私有 IPv4 且强制密码；外部 Host、跨源请求、DNS rebinding 被拒绝；不公开 DB/API/CDP/metrics |
| SEC-02 | 未授权私有读写拒绝；缺失/错CSRF和Origin拒绝；会话旋转/撤销及SSE过期有效；远程无 TLS 或密码拒绝，ADR-035 明确批准的可信私网 HTTP 例外需另验精确绑定/Origin及强制密码 |
| SEC-03 | 非法媒体ID、路径逃逸、符号链接、越权Range拒绝；读取hold与清理竞态不丢文件 |
| SEC-04 | Chromium非root与沙箱实际启用；Cookie不出collector；无未经许可请求或自动写操作 |
| SEC-05 | HTTP/HLS/FFmpeg/搜索 SSRF 对私有/metadata/重定向/DNS变更/超大文件测试全拒绝 |
| SEC-06 | 恶意网页与逐字稿不能改工具权限/预算；任意工具、代码、交易均禁止；引用与数字校验 |
| SEC-07 | DB app无超级用户、owner/DDL、非必要权限；backup只读，迁移账号不进入常驻容器 |
| SEC-08 | 密文备份与密钥分离；错误密钥认证失败；轮换、恢复、旧密钥退役可验证 |
| SEC-09 | 扫描镜像、日志、异常、SSE、导出与Git无真实Cookie/Key/签名URL；诊断权限有效 |
| SEC-10 | 三仓commit/许可/NOTICE、依赖锁、SBOM及镜像扫描记录齐备，高危可利用漏洞阻断 |
| DEP-01 | 环境清单、镜像及依赖版本/digest、宿主CPU架构和资源明确，离线脚本可复跑 |
| DEP-02 | Compose配置/构建/启动真实成功，migrate/recover失败阻止依赖启动；健康检查不能伪通过 |
| DEP-03 | 卷与secret权限、只读根、非root、网络、数据容器重建后保留；无默认真实调用 |
| DEP-04 | 升级、受控停机、隔离备份恢复、epoch及未结费用一致；失败可回退不丢历史 |
| DEP-05 | linux/amd64、linux/arm64分别构建并运行 smoke；Docker Desktop/Linux权限及浏览器兼容记录 |
| DEP-06 | 5路本地合成流与有授权的真实场景，记录P95延迟、资源、丢失及72小时实测 |
| DEP-07 | 所有适用测试、许可与安全、迁移和恢复证据，用户批准上线；受限预览明确标注缺失能力 |
