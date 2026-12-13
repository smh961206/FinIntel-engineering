# DouyinLiveRecorder 直播流逻辑参考记录

- 仓库：`ihmily/DouyinLiveRecorder`
- 固定 commit：`add187f8d8c7ff7d231fcbee45cbb4f1ed247d3a`
- 许可证：MIT
- 参考文件：`src/stream.py`
- 复用门禁：`reference_only`

参考的流选择语义：

- 直播状态字段为 `2` 时视为可获取直播流。
- 优先使用 `stream_url.hls_pull_url_map`，同时暴露 `stream_url.flv_pull_url`。
- 质量不可用时按质量索引回退相邻流。

本项目未复制该仓库源码、依赖或实现代码。POC 使用独立 Playwright 请求观察和预算下载器实现，实际抖音页面请求返回官方 FLV 主机 `pull-flv-f13/f26.douyinliving.com`。
