# ADR-131 抖音短场真实复测（2026-12-20 12:01）

申明辉抖音长期房间 `15600057606`，源码提交 `8cd236a`，场次 `51259e49-08f4-4d24-ae05-34cffe807452`，唯一录制运行 `f4aa2452-29fd-4b47-963b-f6c4ff5a3cc1`。用户说明实际开播后立即下播，未提供精确时刻，因此此次 OFFLINE 与真实操作相符，不能判为误判下播。没有进行运行期修改、重启、停录或清理。

## 实际时间线（北京时间）

| 时间 | 证据 |
| --- | --- |
| 12:00:40.183 | 发布后真实空闲轮询 OFFLINE，目标周期 5 秒，错误 0。 |
| 12:01:12.521 | 系统自动发现 LIVE，创建新会话。 |
| 12:01:12.697 | 自动创建录制运行，距发现约 176 毫秒。 |
| 12:01:42.773 | 监控 OFFLINE。用户随后说明是开播后立即下播，故该状态不能作为错误离线证据。 |
| 12:02:00.865 | 唯一运行 STOPPED/OFFLINE，保存 6162 毫秒录像。 |
| 12:03:22.054 | 监控仍 OFFLINE，等待下播确认。 |
| 12:03:33.341 | 场次 CLOSED/OFFLINE。 |
| 12:03:45.229 | 新一轮监控 OFFLINE，下一轮计划 12:03:50.229。 |

## 已保存媒体

- 官方 HLS MPEG-TS 原件 702556 字节、MKV 640475 字节，视频 H.264 720×1280、音频 AAC；数据库已登记 0～6162 毫秒，1 片，内部无登记缺口。两份媒体文件的 SHA-256 与数据库一致。
- 从 Collector 独立调用 `verify_input`，输出 `RAW_INPUT_VERIFIED 702556 mpegts`，退出 0。整段 MKV 音视频解码至空设备，退出 0，FFmpeg 提示一次视频 DTS `76 >= 76`，保留诊断，待后续时基复核。
- 用户未提供准确开播/下播时间，无法量化实际开头与尾部损失。短场未触发持续录制和断流续录，相关真实验收继续保留。

## WebUI 验收与问题

- 停录后真实浏览器显示“等待下播确认 · 已停止”“停录时检测到平台未开播”“已录时长 00:00:06”。正式关场后显示“已结束”“发现 12:01:12”“确认结束 12:03:33”“已录时长 00:00:06”，与实际数据库状态一致。
- 录制详情回放显示视频加载失败，重试仍失败，真实视频元素 `readyState=0`、画面尺寸 0×0。已正式关场后回放仍失败。
- `docker exec finintel-demo-api-1 nice -n 15 python -m finintel.recording.archive_check 51259e49-08f4-4d24-ae05-34cffe807452` 退出 1。进一步追踪确认 `playback._derive` 调用 `ffmpeg` 发生 `FileNotFoundError`；API 容器 `ffmpeg`、`ffprobe` 均缺失，Collector 两者可用，API 可读取同一 MKV。根因是 ADR-131 新 API 使用不含媒体工具的 runtime 镜像。已保存媒体与回放派生失败属于两个独立事实。
- 待修复：为 API 回放派生配置可用的 FFmpeg/FFprobe，验证新镜像实际能力、短场回放、已有录像回放与归档核验；真实长场持续录制、断流续录、误判下播及完整首尾覆盖另行实播验证。

## ADR-132 回放修复复验（12:22）

- 保留通用后端镜像和 Collector；恢复专用回放 API 镜像，增加 FFprobe、构建版本和实际双轨转封装烟测，并在 auth-local API 的就绪检查加入媒体工具存在性验证。
- `docker build --network=none --pull=false --build-arg FININTEL_IMAGE_TAG=adr131-http2 -t finintel-playback-api:adr132-playback -f deploy/docker/playback.Dockerfile deploy/docker` 退出 0。断网、只读、非 root 候选容器执行 `scripts/smoke_images.sh` 中新增的专用镜像烟测段，输出 `PLAYBACK_IMAGE_SMOKE_PASS`，退出 0。
- 同一候选容器以只读方式挂载本次 640475 字节 MKV，调用正式 `check_clip` 和 `_derive_ts`，两种派生均完整解码成功。TS 派生大小 689020 字节，FFprobe 确认 H.264 视频和 AAC 音频两轨。`pytest -q tests/test_archive_hls.py tests/test_archive_check.py tests/test_playback_timestamp_fallback.py` 35 项通过、退出 0。
- 只读实际发布保护四项均为空，未使用申明辉豁免。验证 Compose 目标差异为 API 镜像及就绪检查后仅更新 API，容器 `34af0580d472`，Collector 仍为 `271a46705532`，原六个服务保持运行，全部七服务健康。实际镜像 FFmpeg 和 FFprobe 均为 6.1.1。抖音监控仍 OFFLINE，错误 0。
- 再次在实际 API 执行 `python -m finintel.recording.archive_check 51259e49-08f4-4d24-ae05-34cffe807452`，退出 0，输出“封存验收通过 1 次 1 片 6162 ms”，断流续录登记为空。MKV 和 HLS 原件 SHA-256 仍与数据库一致。
- 真实已登录 Chrome 打开本场详情，头部“已结束”、确认结束 12:03:33、已录 00:00:06 正常。会话滑条定位开头后播放，视频 `readyState=4`、720×1280、无媒体错误，完整播放到 `ended=true`，浏览器媒体结束时间 6.106 秒，业务会话滑条到 6162 毫秒。回定位中段 3080 毫秒，实际播放器定位 3.080 秒且 `readyState=4`，画面正常。已保存文件完整；浏览器媒体时间与登记时间有 56 毫秒残差，保留供长场时基验收。
- 结论：本次 WebUI 回放失败已修复，正式归档和真实浏览器回放通过。本轮无数据库迁移。长场持续录制、真实断流恢复、实际误判下播及首尾完整覆盖仍须下一轮实播验收。
