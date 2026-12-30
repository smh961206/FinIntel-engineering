# HS-PROD-LIVE-4013 · 采集器清单与关场恢复

## 依据与边界

2026-12-30 现场显示 FFmpeg 已产生分片，第一批发布即核验延期，关场同样缺少清单。按 M1-02、ADR-327、ADR-344，分别验证写权限、录像和识别。不能从播放可用推断清单可信。生产场次、文件摘要和操作回执留在受限运维记录。

本次在 GitHub 以 linkat、test_link、segment_list、fate-segment 检索。按检索时固定版本阅读，未推断最新发行状态。

- [CPython 3.12 的 link 分派](https://github.com/python/cpython/blob/v3.12.12/Modules/posixmodule.c#L4154-L4180)与[目录描述符用例](https://github.com/python/cpython/blob/v3.12.12/Lib/test/test_posix.py#L1585)区分默认参数与目录相对路径。仅检查后者会漏掉生产的双路径调用。运行时以同一镜像实测为准。
- [Moby Linux 配置](https://github.com/moby/profiles/blob/8c7b0d245fcc96dcb12ded02e1c2a976933cda90/seccomp/default_linux.go#L414)及[默认策略测试](https://github.com/moby/profiles/blob/8c7b0d245fcc96dcb12ded02e1c2a976933cda90/seccomp/default_linux_test.go#L91)覆盖调用集合。只对照同用途调用，保持本工程更小的权限范围。
- [FFmpeg 分片器](https://github.com/FFmpeg/FFmpeg/blob/4bd80eb7c749504d6a3715ba95464ef4e2c7b055/libavformat/segment.c#L969)与[CSV 和包计数测试](https://github.com/FFmpeg/FFmpeg/blob/4bd80eb7c749504d6a3715ba95464ef4e2c7b055/tests/fate/segment.mak#L53)支持独立核对分片关闭及帧证据。这里仍需应用层验证归属、摘要、时间和费用幂等。复用现有二进制与项目校验器，无新增依赖或上游源码复制。
## 隔离证据与交付

同摘要 AMD64 原采集器、非 root、能力清空、只读根、无网络、无业务挂载。旧版在两种临时清单的发布位置均返回 EPERM，最终路径均未生成。仅补齐等效调用后重验两类清单和重复写保护，74 秒本地合成 FLV 得到 13 片 TS、2 片 MKV，两次滚动端点为 30023 和 60023 毫秒，最终清单可读。保留 ARM64 配置、默认拒绝、浏览器沙箱、挂载、网络和镜像。

交付前用 scripts/test_m101_sandbox.py、scripts/test_m101_auth_boundary.py 与 scripts/test_recover_interrupted_manifest.py 核对两架构策略、授权边界、关场资格和冲突拒绝。发布和补偿分开申请交付尝试及来宾锁。先在全账号保护、任务、费用和锁检查通过后仅更新 collector，确认唯一采集实例，核对其他服务未变。回退同样先重查，再恢复原策略及同镜像。禁止重复采集。

## 本次关场恢复

仅在人工指定的已关闭单次运行、独立登记录像和输入检查点全部存在，且无费用、无任务冲突时执行。脚本默认预览。先留独立原件副本和一致性数据库快照。禁止将身份材料、录制原件、任务回执或业务日志加入 Git。对隔离副本执行深验，完整重演及三份媒体的轨道比对通过后才采纳方案摘要。只接受与副本完全相符的原始输入、CSV、TS 和 MKV。拒绝其他场次、边界变化、已有音频和已有处理任务。仅追加缺失的清单，相同文件只校验，冲突则停。清单先发布后遇数据库冲突时保留文件，禁止覆盖或盲重跑。

再次检查原录制锁、租约、代次、全账号保护与已登记片段，短事务按已验清单封存本次运行，保留原中断证据和审计记录，不修改原录像、直播结束时间或既有片段。任务由正常维护扫描处理。按本次授权沿用既有预算，核对转写覆盖、任务状态、可读性及费用，出现未知计费先对账。提交后不以整库覆盖回退，保留备份并独立评审任何补偿。范围和状态以 [ADR-346](../adr/ADR-346.md) 及 P2 记录为准。
