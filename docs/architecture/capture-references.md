# 采集参考实现登记 V0.3
用户指定的三个仓库为 POC 参考，不是新增常驻服务或已经验证的依赖。2026-12-13 查阅公开 README、目录和许可证声明。

| 仓库 | 公开说明与许可证 | 参考职责 |
|---|---|---|
| https://github.com/ihmily/DouyinLiveRecorder | MIT，Python/FFmpeg，支持抖音、B站直播 | 循环监听、媒体解析、录制及异常处理 |
| https://github.com/eric1981/douyin-monitor | README声明MIT；Python/Playwright/SQLite | 抖音作品发现、URL身份解析、授权会话、下载/转写流程 |
| https://github.com/hcl-z/bili-video | MIT；Node.js/TypeScript，SQLite | B站二维码授权、动态增量锚点、字幕/ASR流水线、分阶段重跑、加密 |

## 实施约束
- POC 前记录仓库 commit SHA、文件路径、许可文本、依赖及 NOTICE；当前未固定 commit 或完成逐文件审计。仅在许可、平台条款和用户授权范围内使用，不绕过访问限制。
- 优先参考 Python 代码；bili-video 仅参考逻辑并移植到 Python adapter。保留现有 PostgreSQL、React、独立 Collector，不导入三套数据库或 UI。禁止自动关注、点赞、评论等写操作。
- 官方字幕可作为独立原始来源进行质量 POC；默认 DeepSeek ASR 不变，字幕替代方案未获确认。
- 不把公开说明等同于实时可用，分别验证 B站/抖音授权、直播、视频、图文、文章、分页与链接导入。
