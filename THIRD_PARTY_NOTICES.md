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
