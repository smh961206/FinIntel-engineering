# 采集参考实现登记 V0.5
POC-00 登记的三个仓库为只读 POC 参考；用户于 2026-12-14 追加指定
`smh961206/DouyinLiveRecorder` 为补充逻辑参考。它们都不是新增常驻服务或已验证依赖。
POC-00 的 commit、许可证、依赖、SBOM、静态代码与可用性风险审计见
`docs/development/poc/POC-00/report.md`；补充仓库的固定 commit 与门禁记录在
`poc/POC-03/fixtures/references.yaml`。

ADR-022 追加登记 `gallery-dl` 的 OPUS feed 分页行为与 `yutto` 的空间视频
`arc/search` 分页行为。两者仅用于核验接口参数与游标语义，不复制 GPL 源码、不引入依赖。

| 仓库 | 固定 commit | 许可证证据 | 参考职责 | 当前复用门禁 |
|---|---|---|---|---|
| [ihmily/DouyinLiveRecorder](https://github.com/ihmily/DouyinLiveRecorder/commit/add187f8d8c7ff7d231fcbee45cbb4f1ed247d3a) | `add187f8d8c7ff7d231fcbee45cbb4f1ed247d3a` | MIT LICENSE；Copyright 2025 Hmily | 循环监听、媒体解析、录制及异常处理 | 仅可参考；必须先修复 TLS、Cookie、shell 执行和状态恢复问题 |
| [smh961206/DouyinLiveRecorder](https://github.com/smh961206/DouyinLiveRecorder/commit/f731dd283fa3035695d809e9829a56c90ac959af) | `f731dd283fa3035695d809e9829a56c90ac959af` | MIT LICENSE；Copyright 2025 Hmily；`src/ab_sign.py` SHA-256 `3bae4e46…e8ad68` | `src/spider.py` 的抖音 `web/enter` 与 B站 `room_init`/`getRoomPlayInfo`、`src/stream.py` 的流选择、`src/room.py` 的房间身份、`src/ab_sign.py` 签名、`src/bilibili_network.py` 的 B站网络隔离参考 | ADR-102 批准在固定官方只读端点和私有单跳出口内采用经审计的 MIT 纯 Python 签名；固定 Cookie、关闭 TLS、Shell 执行及异常返回空主播对象仍禁止复用 |
| [eric1981/douyin-monitor](https://github.com/eric1981/douyin-monitor/commit/7ec4852f56a09cdcdb1eb287b7b3fc45f2aa9a6c) | `7ec4852f56a09cdcdb1eb287b7b3fc45f2aa9a6c` | 仅 README 声明 MIT；无 LICENSE，GitHub API license=`null` | 抖音作品发现、URL身份解析、授权会话、下载/转写流程 | 法律阻塞；禁止复制源码 |
| [hcl-z/bili-video](https://github.com/hcl-z/bili-video/commit/f298f87cd94b992a3ba74a9955df71d41618bab1) | `f298f87cd94b992a3ba74a9955df71d41618bab1` | MIT LICENSE；Copyright 2026 hcl-z | B站二维码授权、动态增量锚点、字幕/ASR流水线、分阶段重跑、加密 | 仅可参考逻辑；依赖漏洞与自动关注禁止直接复用 |
| [mikf/gallery-dl](https://github.com/mikf/gallery-dl/commit/6eef3e3495d1f232d7d9bcfd75078e2d096dce68) | `6eef3e3495d1f232d7d9bcfd75078e2d096dce68` | GPL-2.0 | OPUS feed `host_mid`、`offset=last opus_id` 与 `has_more` 行为 | 仅可参考逻辑；禁止源码复制或依赖复用 |
| [yutto-dev/yutto](https://github.com/yutto-dev/yutto/commit/2d71f615972a2f584f11eaad5e7cd0e07f53e2d1) | `2d71f615972a2f584f11eaad5e7cd0e07f53e2d1` | GPL-3.0 | 空间视频 `/x/space/wbi/arc/search` 与 `pn/ps` 分页 | 仅可参考逻辑；禁止源码复制或依赖复用 |
| [Johnserf-Seed/f2](https://github.com/Johnserf-Seed/f2/commit/f6be8c0ffba9a127075bbeafe4838716650b6325) | `f6be8c0ffba9a127075bbeafe4838716650b6325` | Apache-2.0 | 抖音数字 UID 直播状态、`room_id` 经 `reflow` 返回 `owner.web_rid`，以及 `webcast_id` 与单次 `room_id` 的语义区分 | ADR-029 仅参考字段和调用顺序；不复制源码、签名实现或依赖 |
| [XieWxx/maxhub-api-skills](https://github.com/XieWxx/maxhub-api-skills) | `main` 文档 | 文档仓库，未作为运行依赖 | 公开说明 `fetch_user_live_videos_by_sec_uid` 可返回 `webcast_id` | 仅作候选方案证据；对应服务为第三方接口，不进入核心路径 |

## 实施约束
- POC-00 三仓库的 Commit SHA、关键文件路径、许可文本、依赖快照、CycloneDX SBOM 和漏洞结果已登记在 `docs/development/poc/POC-00/`。补充仓库的 commit、MIT 许可和复用门禁登记在 POC-03；未对其完整依赖/SBOM 作复用验证。`douyin-monitor` 许可缺口和 `bili-video` high/critical 依赖漏洞阻断代码/依赖复用。
- 优先参考 Python 代码；bili-video 仅参考逻辑并移植到 Python adapter。保留现有 PostgreSQL、React、独立 Collector，不导入三套数据库或 UI。禁止自动关注、点赞、评论等写操作。
- `smh961206/DouyinLiveRecorder` 的 `src/ab_sign.py` 已按 ADR-102 从历史探针扩展为正式 Collector 的受控签名实现；只用于三条固定官方只读请求，不导入上游其他模块或依赖。
- ADR-131 对照同一固定提交的 `src/room.py` 自动解析 `owner.web_rid`、`src/spider.py` 长期房间 web/enter、`src/http_clients/async_http.py` HTTP/2 协商与 `main.py`、`src/stream.py` 取流选择。FinIntel 保留数字 UID 到当前场次再到长期房间的归属核验，采用受控 HTTP/2 传输和空 `msToken` 参数。对应源码摘要见 `THIRD_PARTY_NOTICES.md`。
- ADR-133 对照该固定提交 `main.py` 的 `rw_timeout`、持续重连及录制结束后提前复查机制，双平台采用实际媒体失新期限、受控出口主动取消旧连接、同场候选刷新和逐包缺口核验。参考文件许可及摘要见 `THIRD_PARTY_NOTICES.md`；没有引入上游新的运行依赖。
- 参考项目中的平台字幕能力不纳入本项目；视频文字内容由 DeepSeek ASR/校对产生（ADR-019）。
- 不把公开说明等同于实时可用，分别验证 B站/抖音授权、直播、视频、图文、文章、分页与
  规范直链导入；短链按 ADR-033 不支持。
