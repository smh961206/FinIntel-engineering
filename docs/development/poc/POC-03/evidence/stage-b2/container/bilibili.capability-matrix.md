# bilibili 能力矩阵

- 环境：POC-03 StageA offline fake + Playwright container smoke
- 真实授权：未提供；所有真实能力保持 BLOCKED/NOT_TESTED。

| 能力 | 状态 | 证据范围 | 限制 |
|---|---|---|---|
| official_login_page | BLOCKED | REAL_AUTH_REQUIRED | 阶段A仅验证Fake契约；真实账号、内容范围与请求上限未授权；不得把Fake响应解释为平台能力。 |
| qr_authorization_state_machine | BLOCKED | REAL_AUTH_REQUIRED | 阶段A仅验证Fake契约；真实账号、内容范围与请求上限未授权；不得把Fake响应解释为平台能力；离线状态机已通过，真实二维码流程未执行。 |
| encrypted_storage_state | PARTIAL_PASS | OFFLINE_FAKE | AES-256-GCM 文件格式、AAD、0600、无明文已离线验证；真实 Playwright storage_state 保存/恢复未授权测试。 |
| browser_and_container_restart_session | BLOCKED | REAL_AUTH_REQUIRED | 阶段A仅验证Fake契约；真实账号、内容范围与请求上限未授权；不得把Fake响应解释为平台能力；容器 Chromium sandbox smoke 不等于平台会话恢复。 |
| cookie_expiry_and_permission_denied | BLOCKED | REAL_AUTH_REQUIRED | 阶段A仅验证Fake契约；真实账号、内容范围与请求上限未授权；不得把Fake响应解释为平台能力；离线错误映射已验证，真实Cookie失效/权限拒绝未测试。 |
| creator_identity | BLOCKED | REAL_AUTH_REQUIRED | 阶段A仅验证Fake契约；真实账号、内容范围与请求上限未授权；不得把Fake响应解释为平台能力。 |
| live_status_monitoring | BLOCKED | REAL_AUTH_REQUIRED | 阶段A仅验证Fake契约；真实账号、内容范围与请求上限未授权；不得把Fake响应解释为平台能力；Fake LIVE/OFFLINE/UNKNOWN DTO规范化，不代表平台状态可用。 |
| authorized_live_media_and_adr013_protocol | BLOCKED | REAL_AUTH_REQUIRED | 阶段A仅验证Fake契约；真实账号、内容范围与请求上限未授权；不得把Fake响应解释为平台能力；真实协议、CDN、编码、单上游Spool兼容未验证。 |
| publication_discovery_and_detail | BLOCKED | REAL_AUTH_REQUIRED | 阶段A仅验证Fake契约；真实账号、内容范围与请求上限未授权；不得把Fake响应解释为平台能力。 |
| historical_pagination_incremental_cursor_pinned | BLOCKED | REAL_AUTH_REQUIRED | 阶段A仅验证Fake契约；真实账号、内容范围与请求上限未授权；不得把Fake响应解释为平台能力；Fake分页/置顶/失败不推进游标已验证，真实平台分页未测试。 |
| platform_link_import | BLOCKED | REAL_AUTH_REQUIRED | 阶段A仅验证Fake契约；真实账号、内容范围与请求上限未授权；不得把Fake响应解释为平台能力；离线域名/HTTPS/userinfo/端口/短链分类已验证，短链解析未联网。 |
| collection_security_cap11 | PARTIAL_PASS | OFFLINE_FAKE | 离线已覆盖不安全链接拒绝、凭证密文、SecretStr脱敏、无平台写操作接口；真实凭证泄露、Cookie作用域、平台权限与浏览器重启安全仍待StageB。 |
| real_request_latency_and_platform_version | NOT_TESTED | REAL_AUTH_REQUIRED | 真实请求耗时、平台版本、限频响应和Retry-After均未测试。 |
| video_parts_and_subtitles | BLOCKED | REAL_AUTH_REQUIRED | 阶段A仅验证Fake契约；真实账号、内容范围与请求上限未授权；不得把Fake响应解释为平台能力；Fake分P/字幕规范化通过，真实可得性未测试。 |
| article_and_text_post | BLOCKED | REAL_AUTH_REQUIRED | 阶段A仅验证Fake契约；真实账号、内容范围与请求上限未授权；不得把Fake响应解释为平台能力。 |
