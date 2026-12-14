# POC-03 当前目标机器环境证据 V1

用户确认当前机器即为目标部署机器。本目录记录宿主机、Docker、DNS/TLS 出网、只读容器和
卷写入验证。未访问 B站、抖音、Cookie、媒体或付费接口。

## 宿主机

- macOS 26.7.3，Darwin 25.6.0，arm64。
- 8 个 CPU，16 GiB 内存。
- 根卷可用空间约 195.5 GiB。
- 检测到 8 个 DNS resolver 配置组和 1 个非 link-local IPv6 接口地址。
- `HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY` 及小写对应变量均未设置。
- 未提供企业 proxy、TLS inspection 或自定义防火墙环境。

## Docker

- Docker `29.10.1`。
- Docker server：Linux arm64（`aarch64`），8 CPU，约 7.75 GiB 内存，`overlayfs`。
- 默认 bridge 网络可用。
- 目标环境测试镜像：
  `sha256:1159654b43b0b83fb5d2088b81ff7f72b6c795f001301536beea705fc015f210`。

## 网络和容器

- bridge 容器解析 `example.com` 为 2 个公网 IPv4 地址，全部通过公共地址检查。
- 使用选中的一个地址建立固定连接，TLS 校验原主机名，结果 `TLSv1.3`、`HTTP 200`。
- 容器使用 UID/GID `10001:10001`、只读根、`cap-drop ALL`、
  `no-new-privileges`。
- 以 UID/GID `10001:10001` 向绑定挂载目录写入并读回成功。
- `network=none` 完整离线回归已另行通过。

## 结论与限制

当前机器的 Docker bridge、DNS、公网 TLS、非 root 只读容器和绑定卷写入兼容性通过。

该证据不代表：

- 已经访问真实平台；
- 平台域名、登录、风控、CDN 或真实后台网络可用；
- 72 小时稳定性、磁盘写满、Spool 背压或原生宿主机以外的部署验收；
- Docker Desktop 的虚拟网络行为可以外推到其他 Linux 目标机。

真实平台浏览器后台网络仍需要独立授权窗口。
