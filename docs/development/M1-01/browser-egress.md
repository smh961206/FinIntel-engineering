# M1-01 授权浏览器出口离线验证

2026-12-17，依据 ADR-040、CAP-11、AT-018、AT-039/041。状态为 `mock_only`。

## 实现与验收范围

- backend/src/finintel/auth/egress.py 集中管理平台来源。拒绝短链、异平台、非 HTTPS、带用户信息或显式端口的原始输入。每次请求重新解析，所有地址均须通过校验。混合结果、无结果、超时和非法地址均拒绝，不回退到旧地址。
- 单跳 pinned_tls 使用数字地址和 443 端口，原主机名用于 TLS 身份校验。交付流之前检查对端地址与端口，退出时关闭连接。单测替换了 asyncio.open_connection，检查调用参数、拒绝与关闭行为。这一组不执行真实 DNS 或 TLS 握手。
- backend/tests/test_auth_tls.py 另用 Unix socketpair 与临时自签证书完成真实 TLS 握手。核对 SNI，受信任且域名正确时成功，错误域名或不受信任时均拒绝。只在该测试上下文加载临时信任，加载后删除临时密钥文件。Unix 套接字没有 IP 对端，测试替换该字段，未验证真实 TCP 路径。
- backend/src/finintel/auth/browser.py 与 entrypoints/auth_collector.py 要求显式注入解析器和合成响应。浏览器保持离线，仅接收 GET，合成响应只提供 200 或中止，不提供 HTTP 跳转。页面脚本发起新导航时重新检查来源和地址。Chrome 演练中同域二次解析变为回环地址时导航失败，POST 未进入解析器。双平台遇到混合地址时复验返回 UNKNOWN。
- scripts/m101_platform_fixture.py、m101_compose_collector.py、m101_joint.py、m101_platform_browser.py 使用合成解析结果。网页和跨进程测试继续验证授权、绑定、恢复与回退。浏览器没有接入 pinned_tls，尚未证明真实连接固定或容器级禁止直连。

## 复现

以下命令均退出 0。除最后两条外均在 backend 运行。

| 命令 | 结果 |
|---|---|
| `.venv/bin/pytest -q tests/test_auth_{egress,tls}.py` | 29 项策略和 3 项 TLS 测试通过 |
| `.venv/bin/mypy tests/test_auth_tls.py` 及同文件 Ruff check、format --check | 均通过 |
| `.venv/bin/pytest -q -m 'not integration'` | 146 项通过，含上述 29 项，运行于新增 3 项 TLS 测试之前。46 项未选，Starlette TestClient 有一条依赖弃用提醒 |
| `uv run --offline --isolated --frozen --extra browser python ../scripts/m101_platform_browser.py` | 开启沙箱的 Chrome 离线验证通过 |
| `MYPYPATH=tests/integration:../scripts uv run --offline --isolated --frozen --extra browser mypy src tests ../scripts/m101_{joint,platform_browser,platform_fixture,compose_collector}.py` | 132 个文件通过 |
| `.venv/bin/ruff check` 及 `.venv/bin/ruff format --check`，参数均为 `src/finintel/auth/{egress,browser}.py src/finintel/entrypoints/auth_collector.py tests/test_auth_egress.py ../scripts/m101_{joint,platform_browser,platform_fixture,compose_collector}.py` | 8 个文件通过 |
| `M101_JOINT=1 bash scripts/test_m101_db.sh` | 临时 PG17 测试 9 项、联合测试 2 项通过 |
| `bash scripts/test_m101_compose.sh web` | 合成绑定、重启复用、撤销、回退和恢复通过。临时项目关闭，可能保留专用套接字卷 |

## 后续与回滚

下一步评审浏览器与受控出口的连接方式和部署隔离。真实登录页面的请求方法、跳转和资源来源尚未验证，不能按当前合成结果放宽规则。常驻安全配置及真实扫码需另行审核。无新增依赖、数据库迁移、公开 API 或部署变更。回退时同步撤回上述适配器、入口和脚本变更以及新策略和单测。
