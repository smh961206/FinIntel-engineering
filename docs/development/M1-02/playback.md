# M1-02 · 已封存录像回放与断流定位

2026-12-18，UI-006、AT-003、AT-012、CAP-06、ADR-013。仅播放已登记的本地录像。不取流，不触发录制和模型，不更改原片或录制状态。

## 入口与边界

- 工作台逐字稿上方展开「媒体回放」。浏览器原生控件操作当前片，下方会话滑条使用整场偏移。点击逐字稿时间、主题引用或右侧断流区间重新定位。未录制会话保留空状态，文稿接口失败时录像仍可独立读取。
- 会话区间左闭右开。相邻录像在前片结束后自动播放下一片。出现断流、未登记区间或不可用片段时停止，用户可选下一段。时间轴文字缺口与录制断流分别展示。不会按录制总时长、固定 60 秒或片序号推算偏移。
- 登录后读取 `GET /api/v1/live-sessions/{session_id}/playback`，一次最多 8192 个区间，冲突则拒绝。仅识别已结束且 PTS、内容归属和媒体状态一致的合成封存片及已写最终清单的 STOPPED 试录片。播放路径追加服务器返回的片段 UUID。打开时复核状态、断流、归属和文件摘要，过期返回 410，缺失返回 404，拒绝符号链接。
- 单进程同时最多两次派生与发送。源片最大 64 MiB，按目录描述符读取，不在事务中等待 FFmpeg。源片读取保护在派生结束后释放，客户端只接收独立临时 MP4，支持单区间 Range。正常请求结束清理临时文件。进程硬退出后遗留的读取保护需对账。每个请求重新封装，未做缓存、HLS 或编码转换。仅验证 H.264/AAC。自动换片可能有加载停顿。
- 本机 auth-local 组合使用独立 finintel-playback-api 镜像。先准备同架构同 Ubuntu 版本的 finintel-backend 和 finintel-collector 镜像。使用 deploy/docker/playback.Dockerfile 从本地镜像提取 FFmpeg、动态加载器、依赖与许可文件。只在 FFmpeg 子进程使用该库路径。升级基础镜像需重新构建。普通 Compose 的基础 API 镜像没有 FFmpeg。

## 验证

- backend 中 `.venv/bin/pytest -q tests/test_openapi_contract.py tests/test_session_api.py --tb=short` 退出 0，13 项通过，TestClient 有弃用提示。变更 Python 文件 Ruff、格式、mypy 修正导入和行类型后通过。apps/web 中 `pnpm api:check` 退出 0。
- 独立源码快照中 `bash scripts/test_m1_pipeline.sh` 退出 0，临时 PG17 共 61 项通过。test_playback.py 包含真实 FFmpeg 合成录像、跨片、5 秒缺口、鉴权、跨场次拒绝、Range 206/416、模拟 STOPPED 元数据、篡改、符号链接与读取保护释放。
- apps/web 中 `pnpm build --outDir /private/tmp/m102-play-build` 退出 0，主包约 894 kB，有体积提示。变更 TS 文件 ESLint、Prettier 及 `node_modules/.bin/vitest run LivePage LiveWorkbench` 修正空状态和模拟接口后退出 0，19 项通过。
- backend 中 `uv run --offline --frozen --extra browser --isolated python ../apps/web/scripts/test_live_lookup.py`。首次片内定位超时，补齐 Range 模拟响应及监控接口后退出 0。Chrome 沙箱 390、1440 宽实播合成 MP4，覆盖自动续播、断流停止、显式恢复和文字跳至第二片 1 秒，另有六项原有工作台回归。浏览器使用模拟 API，未在用户库写入样本。
- `docker build --network=none --pull=false -t finintel-playback-api:linux-arm64 -f deploy/docker/playback.Dockerfile deploy/docker` 退出 0。断网只读临时容器执行合成 MKV 派生，输出 48925 字节 MP4，退出 0。

无数据库迁移。回退时恢复上版网页入口、撤回本轮 API 路由和本地镜像配置，只重建 API。保留媒体与原有采集进程。真实录像、长播性能、真机及浏览器编码兼容性尚未验收。下一步可离线压测长场次索引和重复 Range 读取。

## 本机部署记录

- 提交 `35db749`。保留运行实例原有 FININTEL_DATA_DIR、FININTEL_SECRET_DIR 目录引用及 compose.yaml、deploy/auth.compose.yaml、deploy/auth-local.compose.yaml、deploy/lan.compose.yaml 组合。首次仅使用示例环境时密钥挂载路径不符，退出 1，原 API 保持健康。核对原挂载后执行 `docker compose … up -d --no-deps --no-build --pull never --wait --wait-timeout 90 api` 和 `docker exec finintel-demo-web-1 nginx -s reload`，均退出 0。未重建采集器、数据库或执行迁移。
- 保留旧静态文件，复制新资源后原子切换入口。旧入口备份在 `/private/tmp/m102-replay.SUDVMT/previous.html`。本机 8080 的入口、index-BStHl1_I.js、index-KxPH7ggx.css 经 curl 与 cmp 比对一致。API 使用 finintel-playback-api:linux-arm64，FFmpeg 6.1.1。健康接口 200，回放索引及分片未登录均 401，不存在的地址 404。最后七个服务健康。API 仍按本机既有配置挂载工作区源码，可能加载并行改动。未用真实登录会话读取用户录像。
- backend 下 `.venv/bin/python ../scripts/validate_openapi_official.py` 退出 0。工作区 `validate_final_design.py` 因已有本地 secrets 目录退出 1，未改动该目录。以 `git archive 35db749` 导出的独立快照执行同一设计检查退出 0。
