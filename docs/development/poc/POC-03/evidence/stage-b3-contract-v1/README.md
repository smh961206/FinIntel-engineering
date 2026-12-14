# POC-03 Stage B3 作品采集通道离线证据

- 日期：2026-12-14，Asia/Shanghai
- 决策：ADR-017
- 真实平台访问：无
- 真实凭证读取：无
- 结论：离线通道、加密会话复用和归一化契约通过；真实 B3 运行未执行

> 历史说明：本文形成于 ADR-019 之前。平台字幕探测现已从当前代码和能力中移除；
> 下列字幕描述仅记录当时离线版本，不代表当前能力。

## 采集通道

| 平台 | POC 与正式 Adapter 通道 | 接口 |
|---|---|---|
| 抖音 | 授权浏览器正常访问目标主页，只截取页面产生的首方 JSON | `/aweme/v1/web/aweme/post/`、`/aweme/v1/web/aweme/detail/`、`/aweme/v1/web/user/profile/other/` |
| B站 | 加密会话直接请求首方 API | 动态 feed 和 `web-interface/view`（当前已移除 `player/v2` 字幕） |

两个通道均不解析作品 DOM、不接受推荐流中的任意作品 ID、不记录 Cookie 或签名 URL。
正式业务层只能通过 `PlatformAdapter` 使用同一契约。

## 离线实现

- `stage_b3.py`：加载加密 Storage State，按平台执行固定采集通道，规范化作品、分页、
  身份、图文/文章、视频分 P、字幕元数据和统一失败边界。
- `stage_b3_auth.py`：两平台扫码登录并通过 AES-256-GCM 保存 Storage State。
- `poc03_stage_b3_login.sh`、`poc03_stage_b3_run.sh`：参数数组启动固定容器，挂载加密
  会话目录而不把凭证放入命令行。
- `test_stage_b3.py`：覆盖抖音匹配路径去重/分类、B站动态分页和文章/图文归一化、加密
  会话恢复和抖音精确拦截路径。

## 检查命令与结果

```bash
cd poc/POC-03
.venv/bin/ruff check finintel_poc03 tests
.venv/bin/ruff format --check finintel_poc03 tests
.venv/bin/mypy --strict --no-incremental finintel_poc03 tests
.venv/bin/pytest -q
```

实际结果：

- Ruff check：PASS
- Ruff format：PASS，40 files formatted
- mypy strict：PASS，40 source files
- pytest：`102 passed, 5 skipped, 15 subtests passed`
- 跳过项：5 个需要本机 Playwright Chromium 的历史预算守卫测试
- 完整 pytest 因本地测试服务器需要监听 `127.0.0.1`，在受控执行环境中运行

## 未验证

- 真实抖音主页是否在本次页面版本触发三个预期接口及真实响应字段。
- 真实 B站动态 feed 分页、文章/Opus 详情、视频分 P 和字幕正文。
- 独立可撤销身份的 Cookie 过期、撤销、权限拒绝和重新扫码。
- 真实平台请求后 POC-03 CAP-07、CAP-11、AT-018 的最终状态。

因此本目录只证明离线实现和契约，不构成 POC-03 PASSED。
