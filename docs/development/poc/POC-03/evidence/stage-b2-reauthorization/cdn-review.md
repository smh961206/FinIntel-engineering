# POC-03 Stage B2 本次媒体 CDN 审核（历史快照）

> 2026-12-14 ADR-015 修订后，不再要求对媒体 CDN 主机逐域名确认。本文件中的精确主机
> 候选、额度使用和待确认项仅保留为修订前证据。

- 状态：`SUPERSEDED_BY_ADR_015_REVISION`
- 授权激活：`2026-12-14T01:43:25+08:00`
- 授权截止：`2026-12-14T02:43:25+08:00`
- 媒体字节已传输：`0`
- 远端媒体连接：未建立

## 1. B站

本次官方 `getRoomPlayInfo` 重新确认：

- 房间：`7777` / `room_id=545068`
- `uid=8739477`，与目标空间一致
- `live_status=1`
- 未加密、未隐藏、未锁定
- 选择的源：HTTP-FLV、AVC/H.264、AAC

接口当前列出的精确媒体主机：

- `d1--cn-gotcha09.bilivideo.com`
- `d1--cn-gotcha09b.bilivideo.com`
- `d1--cn-gotcha04.bilivideo.com`
- `d1--cn-gotcha04b.bilivideo.com`

首次放行后，正式录制解析到的源主机轮换为 `gotcha04`，守卫在连接前拒绝。
连续只读采样中实际选择到的精确主机为：

- `https://d1--cn-gotcha09.bilivideo.com:443`
- `https://d1--cn-gotcha04.bilivideo.com:443`

如果该请求发生跨 origin 重定向，继续按 ADR-015 立即拒绝，不自动追加重定向域名。

## 2. 抖音

本次只读页面发现：

- 直播间：`https://live.douyin.com/352031498645`
- 协议：FLV
- 连续采样实际观察到的精确媒体主机：

`https://pull-flv-f26.douyinliving.com:443`

`https://pull-flv-f1.douyinliving.com:443`

`https://pull-flv-f11.douyinliving.com:443`

`https://pull-flv-f13.douyinliving.com:443`

媒体请求在连接发出前被预算守卫阻止；媒体字节为 0。

## 3. 当前预算使用

### B站

- 总请求：`60 / 1080`
- 业务 API：`30 / 100`
- 登录：`0 / 150`
- 页面导航：`2 / 30`
- 静态资源：`28 / 500`
- 媒体请求：`0 / 300`
- 媒体字节：`0 / 536870912`

### 抖音

- 总请求：`375 / 1080`
- 业务 API：`0 / 100`
- 登录：`0 / 150`
- 页面导航：`13 / 30`
- 静态资源：`359 / 500`
- 媒体请求：`3 / 300`（被浏览器守卫终止，未发出远端媒体连接）
- 媒体字节：`0 / 536870912`

被拒绝、未发出的媒体尝试保留在审计事件中，不计为实际服务器请求。

## 4. 请求用户确认

请逐项确认是否允许新增：

1. B站精确域名 `d1--cn-gotcha04.bilivideo.com`
2. 抖音精确域名 `pull-flv-f1.douyinliving.com`
3. 抖音精确域名 `pull-flv-f11.douyinliving.com`
4. 抖音精确域名 `pull-flv-f13.douyinliving.com`
5. 若发生跨 origin 重定向，继续拒绝并在产生媒体字节前停止

`d1--cn-gotcha09.bilivideo.com` 与 `pull-flv-f26.douyinliving.com`
已获用户批准并加入现有授权。只有确认后才能将上述新增精确域名加入各自现有授权范围；
额度、有效期和总量不得自动扩容。
