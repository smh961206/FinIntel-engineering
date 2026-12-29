# M1-06 · 系统设置八分区交互稿落地

## 定案前核对

2026-12-29，用户确认八区交互稿。基线 `a210b827` 在概况、运行和服务三处重复配置，查看单项状态需要先读多组技术证据。验收以概况只读、同一操作一个归属、就地知道影响及结果、失败可重试、按来源返回、窄屏可操作为准。

当日用 GitHub 搜索以下项目，均未归档。源码和测试按提交阅读，另核对发行记录。只参考交互，不引入依赖、复制代码或运行上游测试。

| 检索词与项目 | 实现与测试 | 对照与维护 |
|---|---|---|
| Home Assistant frontend · ha-settings-row、ha-config-section | [设置行](https://github.com/home-assistant/frontend/blob/1e1cf1533ce25b2032a6081000aef8b278018e33/src/components/ha-settings-row.ts#L25-L89)、[有异常才展示](https://github.com/home-assistant/frontend/blob/1e1cf1533ce25b2032a6081000aef8b278018e33/src/panels/config/dashboard/ha-config-dashboard.ts#L418-L446)、[健康判定测试](https://github.com/home-assistant/frontend/blob/1e1cf1533ce25b2032a6081000aef8b278018e33/test/data/config_entry_health.test.ts#L88-L126) | Lit 组件按标题、必要说明、操作排成一行。概况按异常条件显示入口，未加载和失败各自判定。借鉴信息层级，不接入订阅框架。12 月 29 日仍有媒体面板变更，发行 [20261125.7](https://github.com/home-assistant/frontend/releases/tag/20261125.7)。 |
| Grafana · DataSourceSettings | [只取安全字段的存在标记](https://github.com/grafana/grafana/blob/8339214946e3dc8340fe33c6c9b239fbd9562647/public/app/features/datasources/api.ts#L156-L188)、[字段映射测试](https://github.com/grafana/grafana/blob/8339214946e3dc8340fe33c6c9b239fbd9562647/public/app/features/datasources/api.test.ts#L230-L267) | React 数据源区分敏感字段、只读标记和版本。单独显示供应商状态，主动管理才展示输入，缺少真实证据不能宣称可调用。不引入集群适配层。12 月 29 日仍在维护浏览器回归，发行 [v13.4.1](https://github.com/grafana/grafana/releases/tag/v13.4.1)。 |

本机沿用 React Query、已有权限和配置发布链路。演示稿示例数据、模拟验证、定时假加载和假退出均不进入产品。改动必须保留原链接、费用追溯和录制保护。

## 交付范围

- 主责 M1-06。按 [ADR-336](../../adr/ADR-336.md) 和 [UI-014、018、024、027、030、035、037、041、043、044、048](../../design/experience.md) 检查八个分区，保留旧地址、对象范围、键盘、失败恢复及窄屏操作。核对共享导航、通知定位、旧服务链接、版本与凭据编辑、配置读取和任务限额。其余业务沿用既有页面。
- 修正概况和服务区重复操作、配置来源难定位、费用汇总不能直接查到对应调用、已保存来源草稿不易发现的问题。原服务参数与凭据轮换保留独立的确认和校验。运行规则保留撤销编辑、版本冲突和基于旧值恢复，费用待核实不自动重发。
- 保留原有部署上限、平台验证、备份与恢复授权。新规则使用现有设置表，无数据库迁移。批量回退不可中断录制，按服务保留原挂载，Worker 逐台排空。真实改密钥、改参数、退出、平台验证、付费、清理和恢复均不作为本次登录验收操作。

## 验证

- `bash scripts/test_m1_pipeline.sh --system-budget` 在隔离 PG17 下两组 4 项和 3 项通过。核对运行设置版本、幂等、审计、还原及在途保护，区分确认离线、疑似下播、错误和限频。账单核对阶段、用途、币种、待核实费用和来源范围。
- `python -B -m pytest -q --tb=short tests/test_openapi_contract.py` 10 项通过，`pnpm --dir apps/web api:generate` 生成 TS 契约，`api:check` 复核通过。更新现行 API 清单。新接口及调用筛选有有效与无效请求样本。
- 设置相关 6 个 Vitest 文件共 82 项通过。`apps/web/scripts/test_external_services_browser.py` 以本地合成数据在 1440、768、390、320 四档宽度检查八区切换、操作和溢出。登录验收与隔离验证分开记录。
