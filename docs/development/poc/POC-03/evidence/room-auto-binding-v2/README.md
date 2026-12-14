# POC-03 直播间仅自动绑定证据

- 日期：2026-12-14（Asia/Shanghai）
- 决策：ADR-025
- 范围：POC 离线实现与契约测试
- 真实平台访问：无

## 修改结果

- 删除人工直播间号和 `--live-url` 第 8 参数。
- 删除 `MANUAL`、人工候选 `PENDING_VERIFICATION` 和用户覆盖路径。
- 删除 B站短号解析、`short_id` 绑定输出和房间号别名。
- B站只从空间资料与官方房间 API 自动获取标准 `room_id`，来源标记
  `BILIBILI_PROFILE_API`，并校验 UID。
- 抖音只从 `sec_uid` 主页首方资料/当前直播入口解析长期 `web_rid`，来源标记
  `DOUYIN_PROFILE`。
- 抖音 `provider_room_id` 仅进入直播会话，不写回账号长期绑定。
- 解析失败为 `UNRESOLVED/UNKNOWN`，只允许自动重试。

## GitHub 方案

- `Johnserf-Seed/f2@f6be8c0ffba9a127075bbeafe4838716650b6325`（Apache-2.0）
  明确区分长期 `webcast_id` 和单次直播 `room_id`；未复制源码。
- `XieWxx/maxhub-api-skills` 文档列出
  `fetch_user_live_videos_by_sec_uid` 返回 `webcast_id`。该文档对应第三方服务，
  FinIntel 不把付费第三方作为核心依赖。

## 测试

```text
ruff check: PASS
mypy: PASS, 44 source files
pytest: 138 passed, 5 skipped, 15 subtests passed
```

覆盖：

- B站自动标准房间解析；
- UID 不匹配拒绝；
- 无 B站 `short_id`/别名；
- 抖音首方资料 `webRid/web_rid` 提取；
- 仅 `room_id` 时不得冒充 `web_rid`；
- 人工参数已从 Stage B2 CLI/脚本移除。

## 未完成

- 尚未在新的真实授权窗口验证同一直播账号跨不同 `provider_room_id` 场次仍解析到同一
  `web_rid`。
- 正式 M1-01/M1-02 的数据迁移、OpenAPI、UI 和 CAS 尚未实现。
