# M1-01 · 浏览器适配与独立进程恢复

2026-12-17。按 ADR-021、025、029、030、039～041，部分覆盖 CAP-01、AT-018、031、039～043、UI-007 和 UI-035。真实平台验收保持未完成。

## 本轮证据

- backend/src/finintel/auth/browser.py 实现扫码、复验、账号身份及房间适配，提供 Collector 装配函数。backend/src/finintel/collection/accounts.py 将抖音 sec_uid 随当场房间 ID 传入 reflow，继续核对返回归属。适配器依赖已有 browser 可选依赖，默认运行入口未变。
- scripts/m101_platform_browser.py 在开启沙箱的 Chrome 中运行，所有页面、响应、图片及登录状态均为合成。覆盖收到二维码后再产生登录态、关闭后新上下文复验、凭据平台隔离、来源拒绝、B 站失效、抖音缺失身份、主页不匹配、双平台房间核验、取消清理。首次演练遇到二维码出现前合成登录完成、抖音中文标签定位超时和类型标注错误，改为按图像事件驱动并明确 UTF-8，修正后复跑通过。
- backend/tests/integration/test_collector_credentials.py 通过独立测试子进程与临时 PG17 验证。扫码等待期间，同时在另一平台身份提交后暂停房间解析，强制结束该子进程。原调用返回 503。启动新进程后旧扫码已过期、旧二维码不可用、原幂等键取回历史账号，按版本刷新得到标准房间号，数据库仅有一条对应账号。该演练用合成适配器，与 Chrome 试验分别执行。

## 最终命令

| 目录 | 命令 | 结果 |
|---|---|---|
| backend | `uv run --offline --isolated --frozen --extra browser python ../scripts/m101_platform_browser.py` | 退出 0，双平台离线浏览器演练通过 |
| 根目录 | `bash scripts/test_m101_db.sh` | 退出 0，8 项临时库集成通过 |
| backend | `.venv/bin/pytest -q -m 'not integration'` | 退出 0，117 通过，45 未选中，Starlette TestClient 弃用提示一条 |
| backend | `.venv/bin/ruff check src tests ../scripts/m101_platform_browser.py` | 退出 0 |
| backend | `uv run --offline --isolated --frozen --extra browser mypy src tests ../scripts/m101_platform_browser.py` | 退出 0，125 个文件 |

## 限制与后续

没有真实扫码、付费、外网调用或常驻服务更新。真实页面的二维码选择器、来源范围、首方请求参数、登录有效期和响应结构仍需受控实测。未验证 Chrome 与独立 Collector 的联合中断、授权命令跨进程回执补全、WAITING_AUTH 按真实授权恢复和运行入口。下一步可继续离线验证授权等待任务恢复，未放行 M1-02。无新增数据库迁移；回退需同步还原适配器协议及测试，保留凭据、账号和回执。
