# Third-party notices

## DouyinLiveRecorder `a_bogus` signer

- Repository: https://github.com/ihmily/DouyinLiveRecorder
- Commit: `add187f8d8c7ff7d231fcbee45cbb4f1ed247d3a`
- Upstream file: `src/ab_sign.py`
- Upstream file SHA-256:
  `3bae4e46e405206357107c15a516f305c635de2b49dff145d41643d5e8e8ad68`
- License: MIT
- Copyright: Copyright (c) 2025 Hmily

FinIntel uses an adapted pure-Python implementation in
`poc/POC-03/finintel_poc03/douyin_ab_sign.py`. Local changes replace the bundled SM3
implementation with the locked `cryptography` package, add strict types and testable
inputs, and remove unrelated upstream code. The implementation does not include fixed
Cookies, TLS-verification disabling, shell execution, or platform write operations.

The upstream license text is reproduced in
`licenses/DouyinLiveRecorder-MIT.txt`.
