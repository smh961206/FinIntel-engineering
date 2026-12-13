# 阶段B运行时原始结果说明

- `bilibili-login-result.json`、`douyin-login-result.json`：扫码完成当时保存的脱敏结果。抖音首次进入登录态时页面标题仍为 `Loading ...`，其身份字段存在短暂竞态；随后 `*-resume-result.json` 才是最终身份证据。
- `bilibili-resume-result.json`、`douyin-resume-result.json`：全新容器解密 Storage State 后执行。
- `bilibili-publication-probe.json`：保留了当时解析器的原始输出。其中 `creator.live.state=LIVE` 来自空间资料提示，不是房间级确认；`bilibili-live-failure.json` 与 `bilibili-live-page.png` 中官方房间页明确显示“房间暂未开播”，后者覆盖该提示。
- `douyin-publication-probe.json`：抖音主页滚动后的分页、置顶、最近 5 条及 2 条视频详情结果。

所有 JSON 的 URL 均已去除查询参数；不含 Cookie、二维码、签名媒体 URL 或个人会话密钥。
