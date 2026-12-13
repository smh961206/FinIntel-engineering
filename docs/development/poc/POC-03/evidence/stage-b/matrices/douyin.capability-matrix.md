# POC-03 抖音真实能力矩阵

- 测试日期：2026-12-13
- 授权目标：`https://www.douyin.com/user/MS4wLjABAAAAz-Nssy-G6nNshJODTK3VpEpjWsH1pMHODDPexGS5K-D6EAo5iASK_qCGRb7M5Rbe`
- 授权账号：用户本人在隔离 Chromium 中主动扫码
- 平台页面版本：网页持续加载，未暴露可稳定识别的构建号
- 浏览器：Chromium `160.0.8195.19`，sandbox 开启
- 证据：`../runtime/douyin-*.json`、`../runtime/user-supplied/observations.json`、
  `../../stage-b2/capture-interface-reference.md`

| 能力 | 状态 | 实测结果 | 限制 |
|---|---|---|---|
| 官方登录页 | PASS | 目标页出现抖音官方扫码登录弹窗 | 仅本次页面版本 |
| 二维码登录完成识别 | PASS | 用户扫码后出现持久会话 Cookie 组合并进入登录态 | 不记录 Cookie 值 |
| 加密 Storage State | PASS | 真实 Playwright state 经 AES-256-GCM 保存；文件和密钥均为 0600，无明文 Cookie | 临时密钥与密文已在测试后删除 |
| Chromium/容器重启恢复 | PASS | 登录容器退出后，新容器解密会话并打开目标主页 | 仅本机 linux/arm64 |
| Cookie 失效及权限不足 | NOT_TESTED | 未故意撤销真实登录；无受限目标可安全构造 403 | 不伪造过期或权限错误 |
| 博主身份解析 | PASS | 解析到李大霄及其 `sec_uid`，主页计数可读取 | 作者与登录账号身份需在正式模型分离 |
| 直播状态监听 | PARTIAL_PASS | 新直播间 `352031498645` 加载并产生官方 FLV 媒体请求 | 页面标题为空，未形成连续轮询/P95 |
| 授权直播媒体及 ADR-013 协议 | PARTIAL_PASS | 真实官方 FLV 源 `pull-flv-f26.douyinliving.com`；H.264 960×540@60fps、AAC 48kHz；PTS跨度约148.867s | 仅20 MiB有界采样，尾帧截断；MKV stream copy/完整5分钟未测 |
| 作品发现及详情 | PASS | 最近最多 5 条作品可解析；2 条视频详情返回 `aweme_detail` 与视频元数据 | 所选最近 5 条均为视频 |
| 历史分页、增量游标、置顶 | PARTIAL_PASS | 观察到 3 个响应页、`has_more`、游标和置顶旧内容 | 未在游标提交后重启复验，也未执行失败不推进生产游标 |
| 平台链接导入 | PARTIAL_PASS | 授权目标主页可由规范 URL 解析 | 未实际解析分享短链 |
| 采集安全 CAP-11 | PARTIAL_PASS | High/Critical 为 0、sandbox 开启、密文保存、未执行写操作、日志未含 Cookie 或签名 URL | 真实过期、权限和跨机器恢复未测 |
| 请求耗时及平台版本 | PARTIAL_PASS | 主页滚动 3 页约 `20908 ms`；两条视频导航约 `8614/7807 ms` | 页面版本未知；耗时仅单次观测 |
| 图文及文字动态 | PARTIAL_PASS | 用户提供的官方主页截图明确标注文章和图文卡片 | 截图证明页面存在，自动 DTO 解析未完成 |
| 文章入口 | PARTIAL_PASS | 用户提供的官方主页截图存在文章卡片 | 未取得文章 URL、正文结构和更新时间 |
| 分 P 及字幕 | NOT_TESTED | 目标最近作品未见相应入口 | 不假设抖音与 B站能力相同 |
| 业务请求预算 | FAIL | 已保存结果若按全部 XHR 统计为 `574`；新版分离后的平台 API 记数为 `207`，但早期探针和过期扫码尝试未能在同一分类器下重算 | 保守口径超过 300；已停止后续抖音请求，不能宣称预算门禁通过 |

## 汇总

| PASS | PARTIAL_PASS | BLOCKED | NOT_TESTED | FAIL |
|---:|---:|---:|---:|---:|
| 6 | 8 | 0 | 2 | 1 |

本矩阵中的 PASS 仅适用于列出的单次真实页面版本和授权范围。`aweme/post` 的 3 页列表、游标和置顶，以及 2 条 `aweme/detail` 视频详情已有真实证据；图文、文章、完整直播录制、Cookie 失效及请求预算门禁未通过。
