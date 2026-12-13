# POC evidence report template

- ID / related ARCH / task / date:
- Environment (CPU, RAM, OS, architecture, container, versions, commit SHA):
- Authorization and budget scope (no actual credentials):
- Data origin, consent, samples, fixture hash:
- Hypothesis / measurable acceptance criterion:
- Commands / exit code / redacted artifact locations:
- Observed results / latency / failures / costs / coverage:
- Reproduction and cleanup steps:
- Status: NOT_RUN / BLOCKED / MOCK_ONLY / FAILED / PASSED
- Remaining risks, next action, ADR needed:

Never mark PASSED from documentation or a mocked result when criterion requires real service. Do not include raw Cookie, API key, signed URLs, or full sensitive logs.
