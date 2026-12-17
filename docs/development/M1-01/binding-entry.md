# M1-01 · 添加平台账号与授权入口联测

2026-12-17。依据 ADR-040，覆盖 CAP-01、UI-007、UI-033～035 和 AT-018 的部分离线场景。真实平台仍未验收。

## 在博主详情页操作

1. 进入已启用的博主档案。还有可绑定平台时，在「平台账号」区域找到「添加平台账号」。两个平台都已绑定时不再提供重复绑定。
2. 离线预览中可展开表单查看主页格式，右下角标注「模拟」，提交禁用。授权通道已接通时直接显示表单。授权过期时从右下角检查对应平台，模拟扫码不能解锁真实绑定。
3. 选择 B站或抖音，填写对应博主的个人主页。仅当本地服务正常、核验通道可用、所选平台凭据有效且可复用、主页格式正确时才允许提交。Collector 在执行时再次检查租约。
4. 点击「核验并绑定」。绑定后打开作品监控，直播监控单独选择。页面重读账号和直播间结果。状态未知时保留历史地址。

## 启动边界

- 新增 backend/src/finintel/entrypoints/auth_api.py 的 create_auth_app 工厂，使用原有 API 初始化、启动恢复检查和私有 Unix 通道。默认路径为 /run/finintel-auth/collector.sock。核验进程离线时凭据查询返回 503，不提供模拟授权接口。
- 新增同目录 auth_collector.py 的 authorization_service，检查库版本、表数量及恢复标记，管理沙箱浏览器、授权通道和关闭清理。必须显式传入离线拦截器，沿用离线上下文。合成平台响应和故障注入仅存在于测试脚本中。
- scripts/m101_joint.py 先执行临时库恢复，再按角色分别构建 API 和独立 Collector。首次运行因恢复进程收到 API 专用配置而退出 1，改为先恢复再配置 API，保留角色检查。scripts/m101_creator_browser.py 验证离线预览页面。
- 页面和测试位于 apps/web/src 下的 pages/CreatorsPage.tsx、pages/CreatorsPage.test.tsx、components/PlatformAuthStatus.tsx 和 App.test.tsx。首次前端测试误改了授权模式下的可访问名称预期，已纠正，只有模拟模式增加标记。

## 验证命令

| 目录 | 命令 | 结果 |
|---|---|---|
| apps/web | `pnpm typecheck`、`pnpm lint`、`pnpm test`、`pnpm build` | 最终退出 0，32 项测试通过。Vite 主包超过 500 kB 的提示仍在 |
| apps/web | `pnpm exec prettier --check src/pages/CreatorsPage{,.test}.tsx src/components/PlatformAuthStatus.tsx src/App.test.tsx` | 退出 0 |
| backend | `.venv/bin/pytest -q -m 'not integration'` | 退出 0，117 通过，46 未选中，一条 Starlette 弃用提示 |
| backend | `.venv/bin/ruff check src/finintel/entrypoints/auth_*.py ../scripts/m101_{joint,creator_browser}.py` 及同范围 `ruff format --check` | 退出 0 |
| backend | `MYPYPATH=tests/integration:../scripts uv run --offline --isolated --frozen --extra browser mypy src tests ../scripts/m101_joint.py ../scripts/m101_creator_browser.py` | 退出 0，128 个文件 |
| 根目录 | `M101_BROWSER=1 M101_JOINT=1 bash scripts/test_m101_db.sh` | 退出 0，9 项 PG17 集成、2 项浏览器及联合测试通过，另有构建后预览页验收。出现一条查询取消并关闭连接日志，最终数据库权限检查通过 |

实际使用 Chrome 在回环地址新建测试博主并通过网页绑定合成 B站主页，刷新后仍可见标准房间号和未开播状态，作品监控已选中。独立断开测试关闭授权浏览器，确认私有通道从 200 变为 503 且套接字移除。另验证抖音授权、刷新和双平台页面回读。没有访问真实平台或修改现有演示数据。

本轮未修改 Compose 默认命令，现有常驻服务未更新。无数据库迁移。回退可恢复原页面并停用可选入口，保留账号、凭据及回执。下一步可离线验证隔离 Compose 项目内的授权入口、服务健康检查与共享卷权限。常驻启用、真实登录、过期重登和正式平台验证仍待授权。
