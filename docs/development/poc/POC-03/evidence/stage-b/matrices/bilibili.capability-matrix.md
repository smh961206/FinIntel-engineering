# POC-03 B站真实能力矩阵

- 测试日期：2026-12-13，直播官方接口复核 2026-12-14
- 授权目标：`https://space.bilibili.com/2137589551`
- 授权账号：用户本人在隔离 Chromium 中主动扫码
- 平台页面版本：未暴露可稳定识别的构建号
- 浏览器：Chromium `160.0.8195.19`，sandbox 开启
- 证据：`../runtime/bilibili-*.json`、`../runtime/user-supplied/observations.json`、
  `../../stage-b2/runtime/bilibili-live-api.json`、
  `../../stage-b2/capture-interface-reference.md`

| 能力 | 状态 | 实测结果 | 限制 |
|---|---|---|---|
| 官方登录页 | PASS | 官方 `passport.bilibili.com/login` 页面加载，二维码可见 | 仅本次页面版本 |
| 二维码登录完成识别 | PASS | 用户扫码后官方 `/x/web-interface/nav` 返回 `isLogin=true` | 未记录二维码内容 |
| 加密 Storage State | PASS | 真实 Playwright state 经 AES-256-GCM 保存；文件和密钥均为 0600，无明文 Cookie | 临时密钥与密文已在测试后删除 |
| Chromium/容器重启恢复 | PASS | 登录容器退出后，新容器解密会话并通过官方 nav 校验 | 仅本机 linux/arm64 |
| Cookie 失效及权限不足 | NOT_TESTED | 未故意撤销真实登录；无受限目标可安全构造 403 | 不伪造过期或权限错误 |
| 博主身份解析 | PASS | 解析到李大霄，creator ID `2137589551` | 登录账号与目标博主是分离身份 |
| 直播状态监听 | PARTIAL_PASS | 官方 `getRoomPlayInfo` 返回 `room_id=545068`、`uid=8739477`、`live_status=1`；页面推广态不能判断开播状态 | 单次接口探测，未执行持续监听、P95 或下播切换 |
| 授权直播媒体及 ADR-013 协议 | BLOCKED | 官方接口返回 AVC AAC 的 HTTP-FLV/HLS 地址及 720P/1080P 清晰度；媒体请求被未授权 CDN 域名预算守卫拒绝，实际捕获 0 bytes | 未验证真实字节、关键帧、MKV stream copy 或 6 秒 Spool；需明确批准官方媒体 CDN 范围 |
| 作品发现及详情 | PARTIAL_PASS | 空间 API 返回最近 5 个视频 ID；打开 2 个视频页 | 视频详情 DTO、分 P 和字幕响应未成功解析 |
| 历史分页、增量游标、置顶 | NOT_TESTED | 仅获得首屏最近 5 条 | 未执行跨页、置顶旧内容和失败不推进游标 |
| 平台链接导入 | PARTIAL_PASS | 目标空间规范 URL 和域名策略通过 | 未实际解析短链或导入作品链接 |
| 采集安全 CAP-11 | PARTIAL_PASS | High/Critical 为 0、sandbox 开启、密文保存、未执行写操作、日志未含 Cookie 或签名 URL | 真实过期、权限和跨机器恢复未测 |
| 请求耗时及平台版本 | PARTIAL_PASS | 空间加载约 `10800 ms`；视频页导航约 `9071/8781 ms`；直播官方接口约 `1121 ms` | 页面/API 版本未知；耗时仅单次观测 |
| 分 P 及字幕 | NOT_TESTED | 视频页已加载，但对应详情响应未进入采集白名单 | 不能据此推断无字幕或无分 P |
| 文章及文字动态 | NOT_TESTED | 空间计数显示 39 篇文章；最近 5 条均为视频，首屏未出现动态列表 | 未访问文章或动态详情 |
| 图文内容入口 | PARTIAL_PASS | 用户提供的官方投稿页截图显示“图文 104”，并展示图文列表 | 截图证明页面能力，不替代自动解析和媒体下载 |
| 业务请求预算 | FAIL | 旧版“全部 XHR”计数在已保存证据中已达 `777`，另有 2 次失败页面尝试未完整记账 | 超过 300；已停止一切后续 B站请求，不能宣称预算门禁通过 |

## 汇总

| PASS | PARTIAL_PASS | BLOCKED | NOT_TESTED | FAIL |
|---:|---:|---:|---:|---:|
| 5 | 7 | 1 | 3 | 1 |

本矩阵中的 PASS 仅适用于列出的单次真实页面版本和授权范围。B站官方直播接口已确认 LIVE 并返回媒体描述，但媒体 CDN 未获批准，真实录制、文章、分 P、字幕及历史预算门禁仍未通过。空间视频列表已有真实子集；动态 `major.archive/draw/opus` 只是候选映射，不能替代文章或图文详情验收。
