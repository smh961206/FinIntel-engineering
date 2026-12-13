# POC-03 Stage B1 请求预算故障注入矩阵

- 环境：linux/arm64 隔离容器，`network=none`；跨容器测试使用 Docker `--internal` 本地网络
- 外部平台访问：无
- 结果：PASS

| 场景 | 注入 | 预期 | 实际 | 状态 |
|---|---|---|---|---|
| 第301次阻止 | 总额度300，顺序请求 | 第301次不发往服务器 | 服务器 `/ok` 命中300，账本300，第301次 `total_quota_exhausted` | PASS |
| 并发原子预留 | 已消耗299，16个线程同时申请最后额度 | 只允许1个 | 1 allowed、15 denied、服务器命中300 | PASS |
| 失败与重试 | `/fail` 返回500并重试3次 | 3次均计数 | 服务器命中3，账本总请求3 | PASS |
| HTTP重定向 | `/redirect` 302到允许目标 | 两跳分别计数并检查目标 | 两次额度、目标命中1 | PASS |
| 越界重定向 | 302到未授权host | 目标发出前拒绝 | 源命中1，目标命中0，`target_not_allowed` | PASS |
| 浏览器重定向 | Playwright 302 | 不使用浏览器自动跟随 | `route.fetch(max_redirects=0)`逐跳预检，导航计数增加2 | PASS |
| 新Context | 同一授权建立第二个Context | 额度不重置 | 两个Context后继续消耗同一账本，第4次拒绝 | PASS |
| 容器重启 | Worker A消耗299后退出，Worker B并发申请 | 额度不重置 | B仅1次成功、15次拒绝，服务器总命中300 | PASS |
| 授权到期 | 时钟越过`valid_until` | 立即拒绝 | `authorization_expired`，服务器无新增命中 | PASS |
| 授权撤销 | 运行中调用revoke | 立即拒绝后续请求 | `guard_closed`，服务器无新增命中 | PASS |
| 未知分类 | 显式提交`UNKNOWN` | 默认拒绝 | `category_not_allowed`，服务器命中0 | PASS |
| 媒体字节上限 | 无Content-Length的24字节以上流，limit=25 | 下载停在25字节 | 文件25字节，账本media_bytes=25，Guard关闭 | PASS |
| 已知媒体超限 | Content-Length=100，limit=50 | 正文不读取、不写文件 | `media_bytes_exhausted`，目标文件不存在 | PASS |
| 账本损坏 | 删除已创建账本后请求 | Fail Closed | `storage_failure`，服务器命中0 | PASS |
| Service Worker | 页面注册`/sw.js` | 禁用且无网络请求 | `navigator.serviceWorker`不可用，`/sw.js`命中0 | PASS |
| Worker/WebTransport/WebRTC | 页面检测通道类型 | 不可用 | 四类构造器均undefined | PASS |
| Beacon | 页面调用`sendBeacon` | 不发请求并返回false | 返回false，`/beacon`命中0 | PASS |
| WebSocket | 页面创建WebSocket | 不连接服务器 | Guard关闭为`uncontrolled_channel`，`/socket`命中0 | PASS |
| 弹窗 | `window.open` | 继承Context守卫 | 弹窗资源经过额度并由服务器记录 | PASS |
| 异常/日志脱敏 | URL含伪token和伪Cookie值 | 异常与证据不含目标URL/query | 异常仅`network request failed`；账本只有host和SHA-256指纹 | PASS |
| 无自动授权 | 未设置`POC03_AUTHORIZATION_ID`启动真实执行器 | 拒绝启动 | 退出2，未创建目录或发出请求 | PASS |
| 清理 | 门禁完成/异常 | 无容器和网络残留 | `docker ps`、`docker network ls` 均为空 | PASS |

## 机器证据

- `offline-container/pytest.txt`：容器内45 passed、11 subtests passed
- `container-restart/seed-result.json`：299次持久占用
- `container-restart/final-result.json`：重启后1 allowed / 15 denied / server_hits=300
- `container-restart/server-hits.txt`：300
- `cleanup.txt`：无容器/网络残留
