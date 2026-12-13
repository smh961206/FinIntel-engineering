# 采集参考实现登记 V0.4
用户指定的三个仓库为只读 POC 参考，不是新增常驻服务或已经验证的依赖。2026-12-13 已完成固定 commit、许可证、依赖、SBOM、静态代码与可用性风险审计；详见 `docs/development/poc/POC-00/report.md`。

| 仓库 | 固定 commit | 许可证证据 | 参考职责 | 当前复用门禁 |
|---|---|---|---|---|
| [ihmily/DouyinLiveRecorder](https://github.com/ihmily/DouyinLiveRecorder/commit/add187f8d8c7ff7d231fcbee45cbb4f1ed247d3a) | `add187f8d8c7ff7d231fcbee45cbb4f1ed247d3a` | MIT LICENSE；Copyright 2025 Hmily | 循环监听、媒体解析、录制及异常处理 | 仅可参考；必须先修复 TLS、Cookie、shell 执行和状态恢复问题 |
| [eric1981/douyin-monitor](https://github.com/eric1981/douyin-monitor/commit/7ec4852f56a09cdcdb1eb287b7b3fc45f2aa9a6c) | `7ec4852f56a09cdcdb1eb287b7b3fc45f2aa9a6c` | 仅 README 声明 MIT；无 LICENSE，GitHub API license=`null` | 抖音作品发现、URL身份解析、授权会话、下载/转写流程 | 法律阻塞；禁止复制源码 |
| [hcl-z/bili-video](https://github.com/hcl-z/bili-video/commit/f298f87cd94b992a3ba74a9955df71d41618bab1) | `f298f87cd94b992a3ba74a9955df71d41618bab1` | MIT LICENSE；Copyright 2026 hcl-z | B站二维码授权、动态增量锚点、字幕/ASR流水线、分阶段重跑、加密 | 仅可参考逻辑；依赖漏洞与自动关注禁止直接复用 |

## 实施约束
- Commit SHA、关键文件路径、许可文本、依赖快照、CycloneDX SBOM 和漏洞结果已登记在 `docs/development/poc/POC-00/`。`douyin-monitor` 许可缺口和 `bili-video` high/critical 依赖漏洞阻断代码/依赖复用。
- 优先参考 Python 代码；bili-video 仅参考逻辑并移植到 Python adapter。保留现有 PostgreSQL、React、独立 Collector，不导入三套数据库或 UI。禁止自动关注、点赞、评论等写操作。
- 官方字幕可作为独立原始来源进行质量 POC；默认 DeepSeek ASR 不变，字幕替代方案未获确认。
- 不把公开说明等同于实时可用，分别验证 B站/抖音授权、直播、视频、图文、文章、分页与链接导入。
