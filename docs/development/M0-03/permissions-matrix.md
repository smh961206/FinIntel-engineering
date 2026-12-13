# M0-03 Secret、容器与数据库权限矩阵

## 主机 Secret

| 项目 | 实际值 |
|---|---|
| Secret 目录 | `0700` |
| Secret 文件 | `0400`，owner 为初始化操作者 |
| 输出 | 不打印值 |
| 覆盖行为 | 已存在文件不覆盖 |

## Docker Compose

Docker Compose 非 Swarm 模式忽略 secret `uid/gid/mode` 元数据。实测源文件为只读且无写位；
应用在启动时复制到 `/tmp/finintel-secrets`：

| 属性 | 实际值 |
|---|---|
| runtime secret 目录 | `0700`, UID/GID 10001 |
| runtime secret 文件 | `0400`, UID/GID 10001 |
| `/run/secrets` | read-only mount |
| 通用 app 镜像 | 不含 psql/FFmpeg |

## 服务密钥范围

| 服务 | DB app | session key | provider key | platform key | 媒体写 |
|---|---:|---:|---:|---:|---:|
| api | 是 | 是 | 是 | 否 | 否 |
| collector | 是 | 否 | 否 | 是 | 是 |
| worker | 是 | 否 | 是 | 否 | 是 |
| scheduler | 是 | 否 | 否 | 否 | 否 |
| migrate | owner | 否 | 否 | 否 | 否 |
| recover | app | 否 | 否 | 否 | 否 |

## 容器

- UID/GID `10001:10001`
- `read_only: true`
- `cap_drop: [ALL]`
- `no-new-privileges:true`
- 仅 Web 发布 loopback port；DB/API 无 host port
- Collector Chromium 保持 sandbox，Fake 模式不发起平台请求

## PostgreSQL

| 角色 | 权限 |
|---|---|
| `finintel_owner` | 迁移/DDL，非常驻应用；非 SUPERUSER/CREATEROLE/CREATEDB |
| `finintel_app` | 业务 DML、序列、Procrastinate DML；无 schema DDL/extension/role |
| `finintel_backup` | SELECT/只读 |

`finintel_app` 对 `platform_credentials` 只能读取非密文字段，不能读取 `ciphertext`。更细的
API/Collector/Worker 专用 DB 角色仍需在 M5-02 及真实平台接入前评审。
