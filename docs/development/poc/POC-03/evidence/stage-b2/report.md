# POC-03 Stage B2 真实直播补充验证

- 日期：2026-12-14
- 授权：第七窗口；B站使用官方公开直播接口复核，抖音使用已保存加密会话的有界直播捕获
- 目标：B站直播 `7777`；抖音直播 `352031498645`
- 媒体上限：每平台不超过 256 MiB；抖音本次主动限制为 20 MiB

## 结论

B站直接打开 `https://live.bilibili.com/7777` 时返回“英雄联盟：曙光预约启动”推广页，
但该页面不能代表官方直播状态。随后调用官方
`/xlive/web-room/v2/index/getRoomPlayInfo` 接口复核，返回：

- `room_id=545068`、`short_id=7777`、`uid=8739477`
- `live_status=1`，房间未加密、未隐藏、未锁定
- `code=0`，接口耗时约 `1121 ms`
- HTTP-FLV AVC 为 H.264 + AAC，当前请求画质 720P，接口同时列出 1080P、2K、4K 等清晰度

因此旧结论“推广页等于未直播”无效。官方接口确认直播中及 URL 解析为
**PARTIAL_PASS**。实际媒体请求被未获批准的 CDN 域名预算守卫拒绝：首次观察
`d1--cn-gotcha04.bilivideo.com` 重定向至
`18803b4d1109f2c02fdf2e62a7e4cc5d.v.smtcdns.net`，第二次接口返回
`d1--cn-gotcha09.bilivideo.com`。两次均未下载媒体字节，故授权直播媒体及
ADR-013 协议验证仍为 **BLOCKED**。

抖音直播页成功返回官方 FLV 媒体源，实际主机为 `pull-flv-f26.douyinliving.com`。在 20 MiB 安全上限内完成一次有界捕获：

- 格式：FLV
- 视频：H.264，960×540，60 fps
- 音频：AAC，48 kHz，双声道
- 视频 PTS：`2800.641s` 到 `2949.508s`，跨度 `148.867s`
- SHA-256：`a09ff1ab1eb618d5224ca983842b6bc7311e8b877f86d5ee7fa5b2e08e79c79f`
- 前 10 秒完整解码：退出码 0
- 整个文件完整解码：未宣称；字节上限截断在流中间，尾帧可能损坏
- 60 秒 MKV stream copy：未测

因此抖音真实直播源和 H.264/AAC 协议兼容性为 **PARTIAL_PASS**，不将 20 MiB 有界样本外推为 5 分钟录制或 ADR-013 完整通过。

## 安全与参考实现

- 最终 linux/arm64 运行镜像索引：`finintel-poc03@sha256:68490f60389998f9cad12cb775fa580ec61f955a101395f994042470f7fc3b6b`
- 最终安全扫描镜像索引：`finintel-poc03@sha256:7d5673ec2cfcd40d07bf31ff4674be0c0da9eb52cf1dafc76509ca4b683d6f87`
- Docker Scout High/Critical：0
- 无网络、只读根、UID/GID `10001:10001` 容器回归：PASS
- 容器内 pytest：`49 passed, 11 subtests passed`；Ruff、format、mypy strict 均为 0
- 仅允许预算策略明确列出的直播前端和媒体主机；未知主机及重定向在连接前拒绝
- 媒体达到 20 MiB 后自动停止并要求清理
- 未执行平台写操作
- 参考 `ihmily/DouyinLiveRecorder` commit `add187f8…` 的流选择语义，只参考逻辑，不复制源码或依赖

## 内容获取接口参考

抖音作品列表 `/aweme/v1/web/aweme/post/`、视频详情
`/aweme/v1/web/aweme/detail/`，以及 B站空间视频
`/x/space/wbi/arc/search`、动态 `/x/polymer/web-dynamic/v1/feed/space`
的可观察字段已整理到 `capture-interface-reference.md`。抖音 3 页列表、游标、
置顶和 2 条视频详情已有真实证据；图文、文章和 B站动态详情仍为候选或未验证，
不得将分享页描述或用户截图外推为自动解析 PASS。

## 清理

捕获完成后删除两平台临时加密会话、密钥、二维码、20 MiB FLV 和临时媒体目录。
B站媒体拒绝场景未产生媒体文件。仓库只保留脱敏 JSON、PTS/ffprobe 结果、
公开页面截图和哈希清单；不保存完整签名 URL。

最终代码检查、无网络容器回归和安全扫描原始输出：

- `offline-container/`
- `host-code-checks.txt`
- `security/final-runtime/`
- `budget-container/`
- `contract-regression.txt`
- `contract-regression-final.txt`
- `capture-interface-reference.md`
