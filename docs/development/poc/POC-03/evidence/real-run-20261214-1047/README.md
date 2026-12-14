# POC-03 真实平台复测 · 2026-12-14 10:47

- 授权引用：`poc03-user-20261214-1047`
- 授权窗口：`2026-12-14T10:47:04+08:00` 至 `2026-12-14T12:47:04+08:00`
- 镜像：`finintel-poc03:auth-20261214-1047`
- 安全扫描镜像：
  `sha256:1620c8a53d632b7ed7e49765a7af18962f48e6fbe43fe615180c68d54c0a981d`
- 安全扫描：751 个包，Critical/High 为 0
- 结论：双平台正常直播取流与 5 分钟 ADR-013 录制通过；作品探测为 `PARTIAL_PASS`，
  POC-03 仍为 `IN_PROGRESS`

## 登录与绑定

- B站：真实扫码成功，加密 Storage State 保存；登录账号身份为 `股债汇三杀`，目标空间
  `8739477` 的身份为 `老实憨厚的笑笑`，两者按设计分离。
- B站房间：标准 `room_id=545068`，`short_id=7777`，UID 匹配，`live_status=1`，
  `binding_state=VERIFIED`。
- 抖音：真实扫码成功，加密 Storage State 保存；目标身份 `李大霄`，`sec_uid` 匹配。
- 抖音房间：`web_rid=50141210842`，内部 `provider_room_id=7718955475999623962`，
  `status=2`，`binding_state=VERIFIED`。
- 抖音 `web/enter` 使用隔离 Chromium 中官方页面生成的短期 `a_bogus` 请求；请求已被
  观察到，完整 URL 未记录。未复制未审计算法、固定 Cookie 或关闭 TLS。

## 5 分钟直播录制

| 平台/路径 | 状态 | 媒体主机 | 视频分片 | Spool | PCM16 音频 | 中继方式 |
|---|---|---|---:|---:|---:|---|
| B站 FLV | PASS | `d1--cn-gotcha09.bilivideo.com` | 6（5×60s+尾片） | 51 | 11 | STREAM |
| B站 HLS | PASS | `d1--cn-gotcha104.bilivideo.com` | 6（5×60s+尾片） | 51 | 11 | HLS |
| 抖音 HLS | PASS | `pull-q3.douyincdn.com` | 6（5×60s+尾片） | 52 | 11 | HLS |

- 三组录制均无重复帧、丢帧、音频 worker 错误或视频解码失败。
- B站 HLS：91 次清单刷新、103 个 HLS 资源请求，全部经过本地 loopback 中继。
- 抖音 HLS：70 次清单刷新、77 个 HLS 分片请求，全部经过本地 loopback 中继。
- 抖音 FLV 两次在 CDN 重定向后连接超时，未读取媒体字节；随后使用正式允许的 HLS
  候选通过，不将 FLV 失败伪装为成功。

## 作品探测

- B站：最近 5 条、重复扫描一致、2 条视频详情、分 P 和 1 条图文详情通过；文章详情未观察。
  状态 `PARTIAL_PASS`。
- 抖音：4 页、39 条增量作品、最近 5 条、2 条视频详情和重复扫描一致；图文和文章未观察。
  状态 `PARTIAL_PASS`。

## 未完成

- 未提供独立可撤销测试身份，真实 Cookie 失效、平台侧撤销和权限拒绝仍未验证。
- B站文章详情、抖音图文/文章样本不足。
- 产品级 `AUTO/MANUAL` 房间绑定、CAS、API、UI 和审计仍属于 M1-01。
- linux/amd64、72 小时长跑和最终生产发布仍未验证。
