# Third-party notices

## DouyinLiveRecorder `a_bogus` signer

- Repository: https://github.com/ihmily/DouyinLiveRecorder
- Audited commits: `add187f8d8c7ff7d231fcbee45cbb4f1ed247d3a` and
  `f731dd283fa3035695d809e9829a56c90ac959af`
- Upstream file: `src/ab_sign.py`
- Upstream file SHA-256:
  `3bae4e46e405206357107c15a516f305c635de2b49dff145d41643d5e8e8ad68`
- License: MIT
- Copyright: Copyright (c) 2025 Hmily

The upstream file is unchanged between those audited commits. FinIntel uses adapted
pure-Python implementations in `backend/src/finintel/auth/douyin_ab_sign.py` for the
Collector and in `poc/POC-03/finintel_poc03/douyin_ab_sign.py` for the retained POC
probe. Local changes replace the bundled SM3
implementation with the locked `cryptography` package, add strict types and testable
inputs, and remove unrelated upstream code. The implementation does not include fixed
Cookies, TLS-verification disabling, shell execution, or platform write operations.

The upstream license text is reproduced in
`licenses/DouyinLiveRecorder-MIT.txt`.

### ADR-131 直播发现与传输逻辑参考

- 审计提交 `f731dd283fa3035695d809e9829a56c90ac959af`（MIT）。
- `src/room.py`：`e20ec07185167993aca5ae485cb394e26be41d978fa260d595a4e71076f0e80f`
- `src/spider.py`：`365d719753cf7a8dbe329d7ebb3d61360ad4b16e2a1613b143ebc83d00bfd543`
- `src/http_clients/async_http.py`：`c876701eb391f8184e2643eb25edc633de5d3bc0cbb0ad121ddaeda8e58aabb1`
- `src/stream.py`：`8c2207ba48f603b6a6a17897ebcd38350861e97fa5ef4c8822138aef38d60fa9`
- `main.py`：`d1cbb3244335d0207b8e80a4392b8b35f2e7c9b67a471d8d8749b6bff3c80ca2`

参考长期房间解析、web/enter、HTTP/2 协商及流选择语义。FinIntel 自行实现受控传输，保留 MIT 签名许可，HTTP/2 新增依赖许可载于锁定的 Python SBOM 和许可证报告。

### ADR-137 媒体连接和录制启动恢复

沿用上列 MIT 审计提交的 `src/stream.py` 与 `main.py`，参考 `get_douyin_stream_url`、`select_source_url`、`start_record`、`get_record_headers` 的选流、普通移动播放器请求及持续重试行为。实现仍由 FinIntel 的受控 HTTPS 媒体出口完成，未导入上游模块或新增依赖。

### ADR-139 B 站官方线路顺序

参考上列 MIT 提交的 `src/spider.py::get_bilibili_stream_data`，采用官方 `Room/playUrl` 的线路选择顺序。FinIntel 独立实现并保留当前官方身份、访问和 AVC 核验；未复制上游代码，无新增依赖。

### ADR-141 抖音原画官方直链顺序

参考上列 MIT 审计提交的 `src/stream.py::get_douyin_stream_url` 和 `main.py::select_source_url` 选择官方直链原画、FLV 优先的顺序。FinIntel 自行实现既有授权媒体门禁下的顺序调整，无上游源代码复制及新增依赖。

### ADR-142 双平台 FLV 首连与 HLS 续录

沿用上列 MIT 提交及文件摘要，复核 `src/spider.py` 的流映射、`src/stream.py` 的相邻画质选择与 `main.py` 的请求头、选流和直接拉流行为。FinIntel 独立实现数字地址串行换址、慢分片期限、授权预取和离线 FFmpeg 对照。未复制上游源代码或引入新组件，SBOM 依赖清单不变。

## BAAI `bge-small-zh-v1.5` model weights (POC-06)

- Repository: https://huggingface.co/BAAI/bge-small-zh-v1.5
- Revision: `7999e1d3359715c523056ef9478215996d62a620`
- Model weights file: `model.safetensors`
- Model weights SHA-256:
  `354763b9b1357bc9c44f62c6be2276321081ed2567773608c0d0785b61d5a026`
- License: MIT (declared in the model card at the pinned revision)

FinIntel downloads these weights only for isolated POC-06 CPU evaluation. The weights are
not committed to Git and no upstream source code is copied. Exact runs pin the revision
and verify the file hashes recorded in
`docs/development/poc/POC-06/evidence/poc-v1/environment.json`.

## 直播详情播放器

- [Bilibili flv.js 1.6.2](https://github.com/bilibili/flv.js/tree/42343088f22619cf014a057b3878fe3d320016a6)，提交 `42343088f22619cf014a057b3878fe3d320016a6`，Copyright (C) 2016 Bilibili。使用 npm 发行文件 `dist/flv.js` 的 NativePlayer 播放 MP4，保留原实现。[Apache-2.0 许可证](licenses/flv.js-Apache-2.0.txt)。
- [hls.js 1.7.5](https://github.com/video-dev/hls.js/tree/b6ecd9bc340d1f16d86aa284918e1509f4e69e58)，提交 `b6ecd9bc340d1f16d86aa284918e1509f4e69e58`，Copyright (c) 2017 Dailymotion。使用 npm 发行文件 `dist/hls.mjs` 播放本地 HLS，保留原实现。[Apache-2.0 许可证](licenses/hls.js-Apache-2.0.txt)。

## Web 公共日期范围选择器

参照 shadcn/ui 注册表的 `date-picker-with-range` 组合方式，在 `apps/web/src/components/ui/` 中使用项目的 Button、Input 和主题令牌实现。以下依赖使用 npm 发行包，版本与完整性见 `apps/web/pnpm-lock.yaml`，传递依赖见 [Web SBOM](docs/development/supply-chain/reports/web.cdx.json)。

- [React DayPicker 9.14.0](https://github.com/gpbl/react-day-picker/tree/a5b0c43c0aec821d24d58ed7e274db54a9a38b11)，提交 `a5b0c43c0aec821d24d58ed7e274db54a9a38b11`，使用 `dist/esm/index.js` 中的日历和时区日期。[MIT 许可证](licenses/react-day-picker-MIT.txt)。
- [Radix Popover 1.4.1](https://github.com/radix-ui/primitives/tree/d1f355f1fbe75639f733d64c6667a8bddf18aee1/packages/react/popover)，npm 构建来源指向提交 `d1f355f1fbe75639f733d64c6667a8bddf18aee1`，使用 `dist/index.mjs` 管理浮层定位与焦点。[MIT 许可证](licenses/radix-react-popover-MIT.txt)。
- [date-fns 4.4.0](https://github.com/date-fns/date-fns/tree/cd53d2538cfa318404eff7ade6449b49bf34562e)，版本标签提交 `cd53d2538cfa318404eff7ade6449b49bf34562e`，使用 `index.js` 和 `locale/zh-CN.js` 格式化日期和中文日历。[MIT 许可证](licenses/date-fns-MIT.txt)。
