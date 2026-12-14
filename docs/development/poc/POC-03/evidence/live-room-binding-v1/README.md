# POC-03 直播房间绑定与抖音 web/enter 离线重实现（历史 V1）

> 本证据中的人工输入、`MANUAL`、B站短号和抖音 `room_id` 长期绑定语义已由 ADR-025
> 取代。当前实现见 `../room-auto-binding-v2/` 和
> `docs/architecture/live-room-binding-v2.md`。

- 日期：2026-12-14
- 范围：B站短号/标准号绑定、抖音 `sec_uid`/`web_rid` 绑定、抖音 `web/enter` 取流
- 真实平台请求：未执行
- 结论：离线实现和测试通过；真实平台、`a_bogus` 和 `web/enter` 响应仍未验证

## 实现内容

- B站输入接受正整数短号、标准号和 `live.bilibili.com/<数字>`；通过
  `getRoomPlayInfo` 规范为标准 `room_id`，保留 `short_id`/输入别名并强制 UID 校验。
- B站媒体选择支持非 DRM AVC FLV、HLS TS 和 HLS fMP4；FLV 优先，所有地址都经过 URL
  校验后进入单上游 relay。
- 抖音新增隔离的 `douyin_web.py`：
  - 动态 Referer；
  - 可选 Cookie，实际脚本从加密 Storage State 提取，源码无固定 Cookie；
  - 本地 `a_bogus` signer 接口，禁止未配置时假成功；
  - `webcast/room/web/enter/` 请求；
  - `data.data[0]`、`data.user`、`sec_uid`、`status` 和 `stream_url` 校验；
  - `pull_datas`、`live_core_sdk_data`、ORIGIN FLV/HLS 与 `VCodec` 解析；
  - 空数据、非 JSON、风控、缺 `stream_url` 和无候选统一显式错误。
- 抖音媒体 Cookie 作为 `MediaSource` 私有请求头，不进入 `repr` 或证据；跨 origin 重定向
  删除 Cookie/Authorization/Proxy-Authorization。
- Stage B2 新增 `bind` 模式：只验证并输出房间绑定，不要求当前直播；`discover`/`record`
  在 LIVE 后继续取流和录制。

## 补充参考审计

用户指定参考 `smh961206/DouyinLiveRecorder`：

- 默认分支 `master`，固定 commit
  `f731dd283fa3035695d809e9829a56c90ac959af`。
- MIT License，Copyright 2025 Hmily。
- GitHub 元数据未标记为 fork，但源码头部保留上游 `ihmily` 作者信息；不推断未证明的
  上游关系。
- 仅参考 `src/spider.py`、`src/stream.py`、`src/room.py`、`src/ab_sign.py`、
  `src/bilibili_network.py` 的逻辑。
- 禁止直接复制固定 Cookie、关闭 TLS、Shell 执行或未审计 `a_bogus` 实现。
- 本次没有复制该仓库源码或复用其依赖。

### B 站参考范围

- `src/spider.py`：`room_init?id=<room>` 读取 UID/直播状态；`Master/info?uid=` 读取主播名；
  H5 接口读取标题；旧 `room/v1/Room/playUrl` 失败后回退 `getRoomPlayInfo`。
- `src/stream.py`：B 站画质映射和直播结束前置判断。
- `src/bilibili_network.py`：B 站后台任务只使用显式代理，不继承系统代理并保留 TLS 证书校验。
- 参考仓库仍有全局 `ssl.CERT_NONE`、固定 Referer/Cookie 和异常后返回空主播/未开播的写法。
  POC 只参考接口与字段关系，继续执行 UID 校验、TLS 校验和显式错误映射。

## 命令与结果

```text
.venv/bin/ruff check . --exclude <user-stage-b3-files>      PASS
.venv/bin/ruff format --check . --exclude <user-stage-b3-files>
                                                             PASS (38 files formatted)
.venv/bin/mypy ... --exclude 'finintel_poc03/stage_b3.*'    PASS (37 files)
.venv/bin/pytest -q --ignore=tests/test_stage_b3.py          95 passed, 5 skipped,
                                                             15 subtests passed
python -m finintel_poc03.offline_runner --output <tmp>       PASS
sh -n scripts/poc03_stage_b2_run.sh                          PASS
```

5 个 skipped 均为本机 Playwright Chromium 不可用的已有测试。完整 pytest 因回环测试服务器
需要在沙箱外运行；没有真实平台网络调用。

工作区原有未跟踪的 `stage_b3.py`、`stage_b3_auth.py`、`tests/test_stage_b3.py` 存在本次
范围外的未定义函数，静态检查暂不覆盖这三个用户文件；本任务相关源码、测试和 Stage B2
均已覆盖。

## 未验证项

- 未配置/运行真实 `a_bogus` 签名模块。
- 未调用真实 `live.douyin.com/webcast/room/web/enter/`。
- 未验证真实 `data.user.sec_uid`、`pull_datas`、ORIGIN 响应形态和 CDN 媒体。
- 未验证真实 B站短号/标准号在目标账号上的离线绑定及直播取流。
- 未验证真实浏览器 Cookie 与 `msToken` 组合、风控、签名过期和频率。

Fake fixture 与单元测试不能替代 AT-045/FLOW-17 的真实平台证据。
