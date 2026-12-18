# M1-02 P0 双平台常态自动录制

[ADR-074](../../adr/ADR-074.md) 已获用户批准。2026-12-18 在本机 finintel-demo 部署，Web 端口 8080。沿用账号的直播监控，不修改作品开关、监控对象或唯一直播平台。

## 配置与运行

基础 Compose 仍默认 Fake。已授权实例在 auth.compose.yaml 及本机覆盖文件之后追加 deploy/auto-record.compose.yaml，Collector 与 auth-egress 必须同时启用。不得同时加载旧单场录制配置。当前本地只读源码快照在 data/releases/auto074-RNqFN7，按 c2a7cbf 加本次 13 个采集模块生成。其 collector.yaml 挂载两端代码并保留部署前的 B 站验收预留编号。AUTO_RECORD_AFTER、AUTO_RECORD_RESERVED_ID、AUTO_RECORD_REVISION 仅用于接续该次验收，新部署无需设置。

再次更新这两个服务时须保留常态覆盖配置和兼容版本。重建前检查无在录、无未封存运行、无有效录制租约。回退时移除常态及本次快照覆盖，恢复之前的兼容普通监听版本，保留媒体和数据库。无需数据库迁移。不要在验收结束后自动回切单场试录或仅监听模式。

## 验证

- backend 下 uv run --offline --isolated --frozen --extra browser 运行 mypy，13 个采集模块及两份测试共 15 文件通过。Ruff check 通过。
- 同环境 python -m pytest -q tests/test_auto_capture.py tests/test_config.py tests/test_bili_trial.py tests/test_recording*.py 退出 0，165 通过。含同平台并发、拒绝错误主播、场次错配、受限媒体和配置互斥。
- `PYTEST_ADDOPTS="-k 'auto_record or bili or manual_stop or live_progress'" bash scripts/test_m1_pipeline.sh` 退出 0，25 通过，57 未选。一次性 PG17、假平台、私有套接字和真实 FFmpeg，双平台各两场，验证每场封存、重复回调及新调度器不重复拉流。测试人工设置两场间的关场状态，不等价于真实自然下播。
- backend 下 `PYTHONPATH=src uv run --offline --isolated --frozen --extra browser python ../scripts/check_auto_record_browser.py` 退出 0。离线沙箱 Chrome 截获合成 web/enter，忽略错误房间，阻止播放器请求 FLV。
- Compose config --quiet、up -d --no-deps --no-build --pull never --wait --wait-timeout 100 auth-egress collector 退出 0。7 服务健康，8080 返回 200。容器内核对 auto_record、capture 开启、付费关闭、无单场限制、两个私有套接字可见。两平台凭证 VALID，B 站一账号 16:01:21 成功轮询 OFFLINE，抖音无已开启监控账号。无在录场次。

## 尚待验收

AT-001、053、054 的真实双平台跨场自动触发、自然下播封存、断流重连及回放仍需真实样本。未人为开播或制造断流。若官网未提供符合要求的 HTTPS FLV、出现交互验证或平台拒绝访问，守卫会停止取流。通过直播详情查看录制状态、失败分类和重连次数。超长直播仍受存储保护限制，未启用转写或付费处理。
