# POC-03 Stage B2 最终镜像安全证据

本目录记录最终 linux/arm64 离线测试镜像的 Docker Scout High/Critical 扫描结果。

SARIF 只包含 Docker Scout 的实际输出；镜像标识单独保存，避免把扫描器终端摘要当作安全通过证据。

- 容器回归镜像索引：`finintel-poc03@sha256:68490f60389998f9cad12cb775fa580ec61f955a101395f994042470f7fc3b6b`
- 安全扫描镜像索引：`finintel-poc03@sha256:7d5673ec2cfcd40d07bf31ff4674be0c0da9eb52cf1dafc76509ca4b683d6f87`
- 两个索引来自相同平台镜像配置；Buildx attestation 使顶层 manifest list 摘要不同
- Docker Scout High/Critical：0
