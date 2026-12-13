# VEX 证据目录

- `proposed/`：尚未审核的 VEX 草案，门禁不采用。
- `approved/`：经安全评审接受的 VEX 文件，可被 `make security-gate` 读取。

批准目录只接受 YAML，每份文档格式：

```yaml
version: "1.0"
statements:
  - cve: CVE-YYYY-NNNNN
    component: example
    version: "1.2.3"
    image_digest: sha256:...
    architecture: linux/arm64
    status: not_affected
    justification: vulnerable_code_not_in_execute_path
    reviewed_by: reviewer identity
    reviewed_at: "2026-12-13T00:00:00Z"
    evidence:
      - path: docs/development/path-to-proof.txt
        sha256: lowercase-sha256
        observation: What the evidence proves.
```

允许的 justification 由 `vulnerability-policy.yaml` 限定。证据路径必须位于
仓库内、文件存在且 SHA-256 一致。提议文件放入 `proposed/` 后不会自动生效。
