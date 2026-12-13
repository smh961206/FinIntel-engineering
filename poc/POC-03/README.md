# POC-03 B站与抖音授权及采集能力验证

本目录只实现 POC-03。阶段A为离线 Fake/契约准备；阶段B真实平台验证必须取得用户对账号、内容范围、请求次数、并发、媒体字节和测试时长的明确授权。

## 当前范围

- 已完成：独立 Python/Playwright 容器、PlatformAdapter 候选接口、授权状态机、Fake 错误分类、限频、游标屏障、链接安全解析、能力矩阵和真实授权清单。
- 默认关闭：任何真实平台网络访问和真实凭证读取。
- 不会实现：M1/M2 业务模块、平台写操作（关注/评论/点赞/投币/收藏）、验证码绕过、DRM/访问限制绕过、真实付费 AI。

## 可复现执行

```bash
./scripts/poc03_offline_check.sh /tmp/finintel-poc03-stage-a
```

脚本构建由固定 Playwright 基础镜像 digest 派生的独立镜像，并在：

- 非 root UID/GID `10001:10001`
- 只读根文件系统
- `cap-drop=ALL`
- `no-new-privileges`
- 无网络
- Chromium sandbox 保持启用

条件下运行 Ruff、mypy、pytest、两个平台 Fake 契约、能力矩阵、参考资料门禁和 Chromium本地内容 smoke。

## 参考代码门禁

`fixtures/references.yaml` 固化 POC-00 的三个 reference commit 与复用门禁。`douyin-monitor` 无 LICENSE，禁止复制源码；`bili-video` 仅参考逻辑，不复制依赖或写操作；`DouyinLiveRecorder` 仅参考逻辑，禁止采用关闭 TLS、硬编码 Cookie 和 shell 字符串。

## 真实阶段入口

[真实授权清单](../../docs/development/poc/POC-03/real-authorization-checklist.md) 必须先由用户逐项确认。未确认前：

- CAP-01、CAP-02、CAP-07、AT-018：`BLOCKED`
- CAP-11：`PARTIAL_PASS`，仅离线安全准备
- 所有真实平台请求耗时、平台版本和协议兼容：`NOT_TESTED`
