# POC-03 抖音 UID 状态双目标对照 · 2026-12-14 15:43

- 授权引用：`cap02-uid-status-compare-user-20261214-1543`
- 授权窗口：`2026-12-14T15:43:40+08:00` 至 `2026-12-14T16:43:40+08:00`
- 决策：ADR-029
- 镜像：`finintel-poc03:uid-status-compare-20261214-1543`
- 平台：抖音
- 请求类型：只读
- HLS 录制：未执行

## 对照目标

| 用户标注 | 数字主播 UID | 身份校验 |
|---|---:|---|
| 开播 | `74907973890` | PASS |
| 未开播 | `1842377753107949` | PASS |

两个目标都使用同一份加密 Storage State。第一个目标完成扫码，第二个目标直接复用
`auth_source=STORED`，没有再次扫码。

## 开播目标

- UID 状态：`LIVE`，`live_status=1`。
- 单场 `provider_room_id=7719020248250288950`。
- reflow 返回相同 room ID、目标 `sec_uid` 和长期 `web_rid=434577089759`。
- 登录态响应：目标用户存在、1 条 `user_live`、`status_code=0`。
- 无登录 Storage State 响应：与登录态分类、状态和 room ID 存在性一致。
- reflow 两种上下文的 room ID、owner、`web_rid` 和房间状态均一致。

## 未开播目标

- 顶层结构：`status_code=0`、`data` 为数组、1 个有效分组。
- `user_live` 条目数：`0`。
- 无效分组数：`0`；目标用户记录：不存在。
- 映射：`TARGET_ABSENT`、`provider_state=UNKNOWN`。
- 登录态与无登录 Storage State 都返回相同的 `TARGET_ABSENT` 结构。
- 未执行 reflow、`web/enter` 或录制。

## 判定

本次没有观察到 Schema 变化，也没有观察到登录 Cookie 导致空结果：

1. 已确认开播目标在两种上下文中都有目标记录；
2. 明确未开播目标在两种上下文中都没有目标记录；
3. 两种响应的顶层字段和 `data/user_live` 结构一致；
4. 空记录不是结构损坏，也不是本次 Cookie 上下文差异。

因此，“缺少目标用户记录”最符合“未开播用户不进入状态返回列表”的语义。不过 ADR-029
当前规定缺失记录映射 `UNKNOWN`，本次运行没有自行修改已批准的 Provider 状态语义。
用户随后批准 ADR-030，将该结构完整的目标缺失语义正式映射为 `OFFLINE`；空 `data` 和
结构异常仍保持 `UNKNOWN`。

## 安全门禁

- linux/arm64，751 个包，镜像 manifest
  `sha256:a51851d52f43ca16ea19434bc2c09da625861f1594657fe28e50a4e1603b6a3d`。
- Critical：0；High：0。
- Medium：240；Low：17，均来自 Docker Scout 全级别扫描结果。
- POC 的现有 High/Critical 门禁通过；不能声称所有严重级别均为 0。

## 数据处置

- 二维码在扫码完成后删除。
- Cookie、AES-256-GCM Storage State 和解密密钥在证据归档后删除。
- 未执行媒体录制，没有媒体文件。
- 未记录 Cookie、密钥、原始响应、`a_bogus` 或签名媒体 URL。

## 代码与离线检查

- 基线 HEAD：`2ded5f5`，运行镜像包含本次尚未提交的状态结构诊断补丁。
- 宿主回归：`170 passed, 5 skipped, 15 subtests passed`。
- Ruff、format、mypy strict 和最终设计静态检查通过。

## 证据文件

- `live-douyin-room-binding.json`
- `offline-douyin-room-binding.json`
- `scout.sarif.json`
