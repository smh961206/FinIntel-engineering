# 架构决策索引

从[架构基线与后续修订](../architecture/decisions.md)按业务定位，通过[替代与修订索引](relations.md)确认调整范围，再读对应 ADR。状态反映决策审批，代码、部署和验收分别核对。历史说明见[历次修订摘要](../history/decisions-through-309.md)。

| ADR | 主题 | 状态 |
|---|---|---|
| [ADR-001](ADR-001.md) | 模块化单体与六服务 | accepted |
| [ADR-002](ADR-002.md) | 持久任务与队列 | accepted |
| [ADR-003](ADR-003.md) | 平台授权与媒体采集 | accepted_direction_poc |
| [ADR-004](ADR-004.md) | 跨平台去重与生命周期 | accepted_direction_poc |
| [ADR-005](ADR-005.md) | 版本与事务一致性 | accepted_direction_poc |
| [ADR-006](ADR-006.md) | AI Runtime与受控工具 | accepted_direction_poc |
| [ADR-007](ADR-007.md) | 混合检索 | accepted_direction_poc |
| [ADR-008](ADR-008.md) | REST与SSE | accepted_direction_poc |
| [ADR-009](ADR-009.md) | 部署与配置安全 | accepted_direction_poc |
| [ADR-010](ADR-010.md) | 外部输入与供应链 | accepted_direction_poc |
| [ADR-011](ADR-011.md) | 观测及备份恢复 | accepted_direction_poc |
| [ADR-012](ADR-012.md) | 实施与发布门槛 | accepted_direction_poc |
| [ADR-013](ADR-013.md) | 单上游短 Spool 与独立音频 Worker | accepted |
| [ADR-014](ADR-014.md) | 镜像漏洞处置、VEX 与限时风险例外 | accepted |
| [ADR-015](ADR-015.md) | 平台采集不设请求预算与主机白名单 | accepted |
| [ADR-016](ADR-016.md) | 直播房间自动绑定与人工覆盖 | accepted_poc_offline_product_not_started |
| [ADR-017](ADR-017.md) | 平台作品采集通道 | partially_superseded_for_bilibili_list_by_ADR-022 |
| [ADR-018](ADR-018.md) | CAP-07 不要求平台字幕 | superseded_by_ADR-019 |
| [ADR-019](ADR-019.md) | 移除平台字幕探测能力 | accepted |
| [ADR-020](ADR-020.md) | 双平台作品分类与统一内容详情 | accepted_poc_real_run_passed |
| [ADR-021](ADR-021.md) | 正式平台登录态持续复用与按需扫码 | accepted_implementation_in_progress |
| [ADR-022](ADR-022.md) | B站投稿视频与图文分源采集 | accepted_poc_offline_formal_pending |
| [ADR-023](ADR-023.md) | 抖音直播流纯 HTTP 直连与本地 `a_bogus` | superseded_by_ADR-026 |
| [ADR-024](ADR-024.md) | B站 Opus 统一归一为图文 | accepted_poc_changed_real_pending |
| [ADR-025](ADR-025.md) | 直播间长期标识与仅自动绑定 | accepted_amended_by_ADR-058 |
| [ADR-026](ADR-026.md) | B站与抖音直播统一使用授权 BrowserContext | accepted_amended_by_ADR-102 |
| [ADR-027](ADR-027.md) | 抖音先解析 `web_rid` 再查询开播状态 | superseded_partially_by_ADR-029 |
| [ADR-028](ADR-028.md) | POC-03 仅验收最近发布的新版 B站图文 | accepted |
| [ADR-029](ADR-029.md) | 抖音按 UID 轮询状态并在开播后解析 `web_rid` | accepted_poc_real_passed_formal_pending |
| [ADR-030](ADR-030.md) | 抖音 UID 状态无目标记录映射为未开播 | accepted |
| [ADR-031](ADR-031.md) | CAP-11 与 AT-018 的权限拒绝验收边界 | accepted_partially_superseded_by_ADR-032_and_ADR-033 |
| [ADR-032](ADR-032.md) | 公开监控范围下取消真实 403 验收门槛 | accepted |
| [ADR-033](ADR-033.md) | 不支持平台短链导入 | accepted |
| [ADR-034](ADR-034.md) | 拆分数据库安全与媒体路径逃逸验收边界 | accepted |
| [ADR-035](ADR-035.md) | 显式私有局域网访问模式 | accepted_private_http |
| [ADR-036](ADR-036.md) | 全局平台授权状态入口 | accepted |
| [ADR-037](ADR-037.md) | B站多 P 视频增量同步与系列关系 | accepted |
| [ADR-038](ADR-038.md) | 抖音跨视频 ID 的语义系列关系 | accepted |
| [ADR-039](ADR-039.md) | 账号自动绑定增量与扫码会话互斥 | accepted |
| [ADR-040](ADR-040.md) | API 与 Collector 本机授权通道 | accepted |
| [ADR-041](ADR-041.md) | 授权确认及撤销原子提交 | accepted |
| [ADR-042](ADR-042.md) | POC-04 财经术语候选与原稿定位 | proposed |
| [ADR-043](ADR-043.md) | 付费工具异常和跨标签页会话 | accepted |
| [ADR-044](ADR-044.md) | 取消后重跑与费用回执一致性 | accepted |
| [ADR-045](ADR-045.md) | POC-04 真实限流转为运行观察 | accepted |
| [ADR-046](ADR-046.md) | 正式产品与 POC-07 搜索及金融数据源范围 | accepted |
| [ADR-047](ADR-047.md) | POC-04 独立盲听与 AI 辅助复核分组 | accepted |
| [ADR-048](ADR-048.md) | POC-04 分级验收与 Codex 复核等效计入 | accepted |
| [ADR-049](ADR-049.md) | 抖音本人完成官方安全验证的可行性审查 | proposed |
| [ADR-050](ADR-050.md) | 抖音本人验证的浏览器部署边界 | proposed |
| [ADR-051](ADR-051.md) | 抖音扫码图片的来源核验和撤回（仅修复与离线验证） | accepted |
| [ADR-052](ADR-052.md) | 抖音出码前一次同址更新（限离线修改和受控诊断） | accepted |
| [ADR-053](ADR-053.md) | 抖音网页内本人接管（离线实验，正式接入待审） | proposed |
| [ADR-054](ADR-054.md) | 合成录制与离线结果的事务发布边界 | proposed |
| [ADR-055](ADR-055.md) | 个人移动端与跨端媒体分发 | accepted |
| [ADR-056](ADR-056.md) | 视频与直播的音画联合分析 | accepted |
| [ADR-057](ADR-057.md) | 抖音专属会话与业务验证 | accepted |
| [ADR-058](ADR-058.md) | 自动解析未命中时手动添加直播间 | accepted |
| [ADR-059](ADR-059.md) | 直播与作品共享平台调度及轮询对比 | accepted_scope_only |
| [ADR-060](ADR-060.md) | 已启用账号的后台直播检测与工作台展示 | accepted |
| [ADR-061](ADR-061.md) | 博主归档、账号解绑与换绑 | accepted |
| [ADR-062](ADR-062.md) | 首次添加与手动历史回溯分阶段验收 | accepted |
| [ADR-063](ADR-063.md) | 已核验 LIVE 自动建立直播会话 | accepted |
| [ADR-064](ADR-064.md) | B 站单场限时自动录制联调 | accepted |
| [ADR-065](ADR-065.md) | B 站当前会话持续录制 | accepted |
| [ADR-066](ADR-066.md) | 直播期间管理与本场停录 | accepted |
| [ADR-067](ADR-067.md) | 本场结束后执行管理操作 | accepted |
| [ADR-068](ADR-068.md) | 未开播时管理操作立即生效 | accepted |
| [ADR-069](ADR-069.md) | 下播操作记录、未执行提醒和批量管理 | accepted |
| [ADR-070](ADR-070.md) | 任务和直播历史记录删除 | accepted |
| [ADR-071](ADR-071.md) | 录制进度与未生成时间轴 | accepted |
| [ADR-072](ADR-072.md) | 本场录制中断原因及有界恢复 | accepted |
| [ADR-073](ADR-073.md) | 直播详情默认播放与会话回看 | accepted |
| [ADR-074](ADR-074.md) | 开启直播监控即自动录制每一场 | accepted |
| [ADR-075](ADR-075.md) | B 站本场首次录制失败后一次性人工复核重录 | accepted |
| [ADR-076](ADR-076.md) | 真实录制分片间隔和异常前缀恢复 | accepted |
| [ADR-077](ADR-077.md) | B 站媒体重定向与常态录制故障恢复 | accepted |
| [ADR-078](ADR-078.md) | 本场 B 站媒体路径脱敏诊断与复核 | accepted |
| [ADR-079](ADR-079.md) | B 站常态录制的 CDN 跳转与连续故障恢复 | accepted |
| [ADR-080](ADR-080.md) | B 站备用播放接口、串行换线与 MKV 毫秒边界 | accepted |
| [ADR-081](ADR-081.md) | 录制时长、直播分片发布和本场回看 | accepted |
| [ADR-082](ADR-082.md) | 真实录制相邻分片核验和已关场录像补登记 | accepted |
| [ADR-083](ADR-083.md) | 本场 B 站无媒体预检失败后的人工续录 | accepted |
| [ADR-084](ADR-084.md) | 归档回放衔接毫秒级分片间隔 | accepted |
| [ADR-085](ADR-085.md) | 抖音授权直播页取流与预检恢复 | accepted |
| [ADR-086](ADR-086.md) | 抖音直播页主播字段兼容与首包中断恢复 | accepted |
| [ADR-087](ADR-087.md) | 抖音官方 FLV 协议升级与本场人工续录 | accepted |
| [ADR-088](ADR-088.md) | 真实 TS 的 H.264 B 帧边界校验 | accepted |
| [ADR-089](ADR-089.md) | 逐片录制计时与正常分片间隔衔接 | accepted |
| [ADR-090](ADR-090.md) | 抖音冷流 CDN 主机校验 | accepted |
| [ADR-091](ADR-091.md) | 抖音常态录制与 B 站共用 CDN 主机校验 | accepted |
| [ADR-092](ADR-092.md) | 首个 MKV 封存前的人工恢复 | accepted |
| [ADR-093](ADR-093.md) | 直播场次的实际平台标题 | accepted |
| [ADR-094](ADR-094.md) | 抖音临时监听故障恢复与已公布首段自动接管 | accepted |
| [ADR-095](ADR-095.md) | 双平台登录状态自动复核与监听恢复 | accepted_partially_superseded_by_ADR-274 |
| [ADR-096](ADR-096.md) | 录制时长按实际场次跨度显示与 B 帧边界容差 | accepted |
| [ADR-097](ADR-097.md) | 在录媒体的身份复核短时宽限 | accepted |
| [ADR-098](ADR-098.md) | 删除直播记录时清理本场录播文件 | accepted |
| [ADR-099](ADR-099.md) | 抖音在播与取流页短暂不一致的有界复核 | accepted |
| [ADR-100](ADR-100.md) | 抖音受信 CDN 跳转兼容普通路径点号 | accepted |
| [ADR-101](ADR-101.md) | 临时身份未知的监控状态投影 | accepted |
| [ADR-102](ADR-102.md) | 抖音受控签名直连与直播传输租约 | accepted |
| [ADR-103](ADR-103.md) | 直播续录准入窗口与身份恢复后的一次性续录 | accepted |
| [ADR-104](ADR-104.md) | 开发测试部署的直播录制保护门禁 | accepted |
| [ADR-105](ADR-105.md) | 直播与归档回放的小窗连续播放 | accepted |
| [ADR-106](ADR-106.md) | 未下播直播不设自动重连次数上限 | accepted |
| [ADR-107](ADR-107.md) | 抖音直连 Cookie 容错与自动录制候选轮换 | accepted |
| [ADR-108](ADR-108.md) | 受信抖音 CDN 主机标签交由 DNS 与 TLS 校验 | accepted |
| [ADR-109](ADR-109.md) | 受信 B 站 CDN 主机标签交由 DNS 与 TLS 校验 | accepted |
| [ADR-110](ADR-110.md) | MKV 音频缺省时长的保守边界推导 | accepted |
| [ADR-111](ADR-111.md) | 抖音直连 reflow 固定参数兼容 | accepted |
| [ADR-112](ADR-112.md) | 首录前等待与瞬时 reflow 业务拒绝 | accepted_partially_superseded_by_ADR-124 |
| [ADR-113](ADR-113.md) | 已核验 reflow 媒体优先进入录制 | accepted |
| [ADR-114](ADR-114.md) | 完整关闭 MKV 末片的受限自动恢复 | accepted |
| [ADR-115](ADR-115.md) | 常态连续录制的已验证边界衔接与末端窄 TS 处理 | accepted |
| [ADR-116](ADR-116.md) | 临时录制失败投影与抖音候选全轮换 | accepted |
| [ADR-117](ADR-117.md) | 已发现直播的热重试与低等待续录 | accepted |
| [ADR-118](ADR-118.md) | 直播连续捕获、同进程换线与真实缺口保留 | accepted |
| [ADR-119](ADR-119.md) | 发现到首录的官方响应交接与同轮预检恢复 | accepted |
| [ADR-120](ADR-120.md) | 抖音已绑定账号的快速开播确认与5秒监控周期 | accepted |
| [ADR-121](ADR-121.md) | 换线后的亚帧边界与已关闭TS尾段恢复 | accepted |
| [ADR-122](ADR-122.md) | 快速 enter 的瞬时失败重试与暂停边界 | superseded_by_ADR-124 |
| [ADR-123](ADR-123.md) | B站与抖音统一直播监控节奏和录制生命周期 | accepted |
| [ADR-124](ADR-124.md) | 官方房间独立发现开播、失败立即回退与下播确认即时刷新 | accepted |
| [ADR-125](ADR-125.md) | 双平台预检恢复、稳定退避与候选容错统一 | accepted |
| [ADR-126](ADR-126.md) | 双平台录制时间边界、授权续签及异常媒体恢复 | accepted |
| [ADR-127](ADR-127.md) | 双平台持续采集与媒体完整性核验解耦 | accepted |
| [ADR-128](ADR-128.md) | 双平台疑似下播、续录发现和已接收媒体持久化保护 | accepted |

| [ADR-129](ADR-129.md) | 双平台备用 HLS、在线派生恢复、原始分卷与跨运行封存 | accepted |
| [ADR-130](ADR-130.md) | 错误下播复核、同场 HLS 续接及直播跟随延迟 | accepted |
| [ADR-131](ADR-131.md) | 长期房间自动发现与抖音直播直连 | proposed_pending_user_review |
| [ADR-132](ADR-132.md) | 专用 WebUI 回放 API 镜像验证 | proposed_pending_user_review |
| [ADR-133](ADR-133.md) | 双平台及时发现、媒体失新恢复与片内缺口证据 | proposed_pending_user_review |
| [ADR-134](ADR-134.md) | 直播录制存储优化提前及安全回收 | accepted |
| [ADR-135](ADR-135.md) | 双平台源媒体重复时间戳与可信派生修复 | proposed_pending_user_review |
| [ADR-136](ADR-136.md) | 双平台 FLV 首选、HLS 失新回退及短回拨尾片恢复 | proposed_pending_user_review |
| [ADR-137](ADR-137.md) | 双平台录制启动瞬时故障恢复及统一媒体连接 | proposed_pending_user_review |
| [ADR-138](ADR-138.md) | 下播确认期切换保护与抖音原画 FLV 及时获取 | proposed_pending_user_review |
| [ADR-139](ADR-139.md) | 实测成功线路优先、原始输入首录时间及跨协议恢复 | proposed_pending_user_review |
| [ADR-140](ADR-140.md) | 双平台录制媒体预警与快速恢复 | proposed_pending_user_review |
| [ADR-141](ADR-141.md) | 抖音官方原画 FLV 顺序与有界开播探测 | proposed_pending_user_review |
| [ADR-142](ADR-142.md) | 双平台 FLV 首包、HLS 慢片与续录证据 | proposed_pending_user_review |
| [ADR-143](ADR-143.md) | FLV 临时解析重试、HLS 清单失新和录制质量 | proposed_pending_user_review |
| [ADR-144](ADR-144.md) | 双平台 FLV 试录与自动录制共用 CDN 主机策略 | accepted |
| [ADR-145](ADR-145.md) | 平台资源换域与凭证隔离 | proposed_pending_user_review |
| [ADR-146](ADR-146.md) | 双平台清单重读、续录衔接与重复帧核验 | proposed_pending_user_review |
| [ADR-147](ADR-147.md) | 重连计时与原件独立封存 | proposed_pending_user_review |
| [ADR-148](ADR-148.md) | 双平台收件停滞与下播确认 | proposed_pending_user_review |
| [ADR-149](ADR-149.md) | Collector 启动时独立恢复直播监控 | accepted |
| [ADR-150](ADR-150.md) | 双平台直播监控临时故障快速恢复 | accepted |
| [ADR-151](ADR-151.md) | 真实录制音频与实时 ASR 的受控试用 | proposed_pending_user_review |
| [ADR-152](ADR-152.md) | 本人下一场直播 ASR 一次性试用 | accepted |
| [ADR-153](ADR-153.md) | 实时 ASR 音量对照及财经术语候选校对 | accepted |
| [ADR-154](ADR-154.md) | 财经词库管理与版本发布 | accepted |
| [ADR-155](ADR-155.md) | 逐字稿语义段落、完整句子与分片级回放定位 | accepted |
| [ADR-156](ADR-156.md) | 下播覆盖率与整场标准总结的前端展示 | accepted |
| [ADR-157](ADR-157.md) | 外部服务管理中心与调用准入策略 | accepted |
| [ADR-158](ADR-158.md) | 已接入 AI 场景的提示词集中管理 | accepted |
| [ADR-159](ADR-159.md) | 外部服务正式目录及设置页导航 | accepted |
| [ADR-160](ADR-160.md) | 外部服务已发布运行配置及加密凭据 | accepted |
| [ADR-161](ADR-161.md) | 双平台直播监控独立开关 | accepted |
| [ADR-162](ADR-162.md) | 同一博主双平台独立录制 | accepted |
| [ADR-163](ADR-163.md) | DeepSeek 供应商统一凭据 | accepted |
| [ADR-164](ADR-164.md) | M1-06 场景模型分配 | accepted |
| [ADR-165](ADR-165.md) | 双平台自动录制优先高画质 | proposed_pending_user_review |
| [ADR-166](ADR-166.md) | 博主管理入口精简 | accepted |
| [ADR-167](ADR-167.md) | 直播读取失败持续重试 | accepted |
| [ADR-168](ADR-168.md) | 直播全流程优先交付与逐字稿整场总结 | accepted |
| [ADR-169](ADR-169.md) | 下一场授权直播的自动文字处理及尾窗恢复 | accepted |
| [ADR-170](ADR-170.md) | 按博主平台账号长期自动处理直播 | accepted |
| [ADR-171](ADR-171.md) | 业务列表与选择器显示实际总页数 | accepted |
| [ADR-172](ADR-172.md) | 单场主题生成与逐字稿报告自动发布 | proposed |
| [ADR-173](ADR-173.md) | 直播自动处理全局设置及博主继承或独立配置 | accepted |
| [ADR-174](ADR-174.md) | 长期主题、总结及分层恢复 | accepted |
| [ADR-175](ADR-175.md) | Web 页面一致性与编辑状态保护 | proposed |
| [ADR-176](ADR-176.md) | 系统总预算与单场下播预留 | accepted |
| [ADR-177](ADR-177.md) | 直播主题收束、总结引用与详情补读 | accepted |
| [ADR-178](ADR-178.md) | 直播发布恢复、分章续算和覆盖诊断 | accepted |
| [ADR-179](ADR-179.md) | 标准直播处理与外部调用账单 | accepted |
| [ADR-180](ADR-180.md) | 本地强制对齐与逐句回放 | accepted |
| [ADR-181](ADR-181.md) | 财经词库词条调用次数 | proposed |
| [ADR-182](ADR-182.md) | 常规直播取消累计次数限制，调用记录全量分页 | accepted |
| [ADR-183](ADR-183.md) | 直播详情时间轴精简操作 | accepted |
| [ADR-184](ADR-184.md) | Web 总览移除独立搜索 | accepted |
| [ADR-186](ADR-186.md) | 整场总结按专题综合，时间轴独立保留 | accepted |
| [ADR-188](ADR-188.md) | 以录音停顿确定逐字稿回放区间 | accepted_local_pilot |
| [ADR-189](ADR-189.md) | 直播提示词分阶段编辑与历史总结对照 | accepted_scope_only |
| [ADR-190](ADR-190.md) | 直播分析提示词真实评测与发布验证 | accepted_scope_only |
| [ADR-191](ADR-191.md) | 直播音频补投时钟与空识别窗口 | accepted |
| [ADR-192](ADR-192.md) | 直播逐字稿的音频连续性与分章恢复 | accepted |
| [ADR-193](ADR-193.md) | 直播阶段进度、时间轴摘录恢复与单阶段复算 | accepted |
| [ADR-195](ADR-195.md) | 直播关场恢复与按页复核 | accepted_scope_only |
| [ADR-196](ADR-196.md) | 关闭监控后的单场积压恢复 | accepted_scope_only |
| [ADR-197](ADR-197.md) | 已停监控场次的整场总结补算与验收 | accepted_scope_only |
| [ADR-198](ADR-198.md) | 抖音身份复核补齐本人验证交接 | accepted |
| [ADR-199](ADR-199.md) | 抖音本人验证窗的领取与控件识别补齐 | accepted |
| [ADR-200](ADR-200.md) | 逐字稿回放改用真实片头，收紧片内估计并扩展停顿切分 | accepted |
| [ADR-201](ADR-201.md) | 直播处理失败、关场封存与任务统计修复 | accepted |
| [ADR-202](ADR-202.md) | 底部状态栏不再展示本地会话验证状态 | accepted |
| [ADR-203](ADR-203.md) | 复制整场总结时带上本场直播标题 | accepted |
| [ADR-204](ADR-204.md) | 状态栏任务与今日入账进入对应页面 | accepted |
| [ADR-205](ADR-205.md) | 调用账单独立为设置分区，调用记录关联任务详情 | accepted |
| [ADR-206](ADR-206.md) | 提示词执行日志展示关联任务并进入任务详情 | accepted |
| [ADR-207](ADR-207.md) | 设置状态页、统一密钥与默认允许调用 | accepted |
| [ADR-208](ADR-208.md) | 提示词执行日志收起为两行，展开后再进入任务详情 | accepted |
| [ADR-209](ADR-209.md) | 提示词目录在单一接入状态时取消分组 | accepted |
| [ADR-210](ADR-210.md) | 密钥与服务页不再放置调用账单入口 | accepted |
| [ADR-211](ADR-211.md) | 任务详情展示下播总结步骤结果 | accepted |
| [ADR-212](ADR-212.md) | 处理进度汇总入口进入本场任务筛选 | accepted_partially_superseded_by_ADR-281 |
| [ADR-213](ADR-213.md) | 处理进度弹窗去掉单独重新处理 | accepted_partially_superseded_by_ADR-281 |
| [ADR-214](ADR-214.md) | 分片序号作为直播与任务的定位入口 | accepted |
| [ADR-215](ADR-215.md) | 财经词库支持丢弃未发布草稿 | accepted |
| [ADR-216](ADR-216.md) | 密钥与服务策略支持草稿、发布和丢弃 | accepted |
| [ADR-217](ADR-217.md) | 完整 EOF 后等待本轮同场复核完成 | accepted |
| [ADR-218](ADR-218.md) | 抖音身份复核首页漏响应后补读官方身份接口 | accepted |
| [ADR-219](ADR-219.md) | 最终时间轴运行时检查按序闭合 | accepted |
| [ADR-220](ADR-220.md) | 部分完成不计未恢复失败，关场摘录不再写主题待重建 | accepted |
| [ADR-221](ADR-221.md) | 未知费用不冻结后续直播窗口，关场按已披露缺口收尾 | accepted |
| [ADR-222](ADR-222.md) | 跨批次单帧 AAC 重叠按前段终点接续 | accepted |
| [ADR-223](ADR-223.md) | 关场报告发布后补建最终时间轴 | accepted |
| [ADR-224](ADR-224.md) | 关场覆盖按已核验音频接头和包时钟空洞对齐缺口 | accepted |
| [ADR-225](ADR-225.md) | 调用费用改用「用量与费用」并在总览展示本月入口 | accepted |
| [ADR-226](ADR-226.md) | 实时时间轴按 3～5 分钟增量，最终时间轴按大主题归并 | accepted |
| [ADR-227](ADR-227.md) | PT-010 常规详述要求展开过程、依据与条件 | accepted |
| [ADR-228](ADR-228.md) | 段头移除分片入口，句首仅在可信锚点处精确定位 | accepted |
| [ADR-229](ADR-229.md) | 总览恢复任务动态展示进行中任务 | accepted |
| [ADR-230](ADR-230.md) | 直播处理按五个提示词阶段加转写统一任务类型 | accepted |
| [ADR-231](ADR-231.md) | 未启用自动采纳时本地直通实时校对，减少无效模型请求 | accepted |
| [ADR-232](ADR-232.md) | 正式业务提示词由冻结模板维护业务规则，宿主仅保留协议边界 | accepted |
| [ADR-233](ADR-233.md) | 任务详情更多详情改为页头入口与右侧抽屉 | accepted |
| [ADR-234](ADR-234.md) | 任务列表直播来源条补充本场基本信息 | accepted |
| [ADR-235](ADR-235.md) | 优化系统组件与目录导航，任务抽屉改为纵向直接展开 | accepted |
| [ADR-236](ADR-236.md) | 下播总结采用独立批处理进程、有界并行与叶子精简预算 | accepted |
| [ADR-237](ADR-237.md) | 提示词评测任务分列评测类型与样本来源，直播仅为可选样本 | accepted |
| [ADR-238](ADR-238.md) | PT-010 恢复明确的金融表述约束并保留内容决定章节 | accepted |
| [ADR-239](ADR-239.md) | 收窄任务详情抽屉并精简回放节点、总结提示与字幕位置 | accepted |
| [ADR-240](ADR-240.md) | 回放分段刻度再精简，悬停保留指针时间与小标题 | accepted |
| [ADR-241](ADR-241.md) | 直播 AI 闭环恢复、总结版本固定与未知调用受控对账 | accepted |
| [ADR-242](ADR-242.md) | 任务更多详情收敛为三个信息组 | accepted |
| [ADR-243](ADR-243.md) | 任务详情展示 A/B 评测结果并精简诊断与侧栏布局 | accepted |
| [ADR-244](ADR-244.md) | 失败 ASR 的受控重试与放弃删除 | accepted |
| [ADR-245](ADR-245.md) | PT-004 分窗完成后先发布最终大主题时间轴 | accepted |
| [ADR-246](ADR-246.md) | 低电平空识别的一次自动增益恢复 | accepted |
| [ADR-247](ADR-247.md) | 直播 AI 修复轮次、租约抖动与外部调用状态 | accepted |
| [ADR-248](ADR-248.md) | 直播补算不把已引用锚点当作断流，部分总结显式显示覆盖不完整 | accepted |
| [ADR-249](ADR-249.md) | 租约丢失时关闭仍为运行中的模型记录 | accepted |
| [ADR-250](ADR-250.md) | 无语音覆盖语义、分章校验一致性与首次调用前拆窗 | accepted |
| [ADR-251](ADR-251.md) | 直播实时时间轴每个 3～5 分钟窗口只发布一条整窗总结 | accepted |
| [ADR-252](ADR-252.md) | 音频缺口按相邻音频片段的实际边界投影，避免毫秒漂移阻断收尾 | accepted |
| [ADR-253](ADR-253.md) | 未外发且无费用的 PT-004 本地预检失败可在修复后以新身份恢复一次 | accepted |
| [ADR-254](ADR-254.md) | 下播总结直接携带冻结后的最终逐字稿 | accepted |
| [ADR-255](ADR-255.md) | 下播时间轴保留大主题边界，正常内容按 3～5 分钟组织 | accepted |
| [ADR-256](ADR-256.md) | 时间轴标题在生成与写入时收敛为短主题名 | accepted_partially_superseded_by_ADR-289 |
| [ADR-257](ADR-257.md) | 一场一个持续运行的下播处理工作流 | accepted |
| [ADR-258](ADR-258.md) | 区分任务执行成功与内容部分覆盖 | accepted |
| [ADR-259](ADR-259.md) | 空识别结束后按真实正文计算覆盖并显示输入终态 | accepted |
| [ADR-260](ADR-260.md) | DeepSeek 聊天 Token 按峰谷与缓存分类计价 | accepted |
| [ADR-261](ADR-261.md) | 停用最终时间轴并恢复逐任务下播总结 | accepted |
| [ADR-262](ADR-262.md) | 多 Worker 共享 Pro 已加载标记的写入责任 | accepted |
| [ADR-263](ADR-263.md) | 模型调用提示词证据归任务详情 | accepted |
| [ADR-264](ADR-264.md) | 按任务类型统一任务中心与详情展示 | accepted |
| [ADR-265](ADR-265.md) | 下播阶段速报与总结节点即时接续 | accepted_partially_superseded_by_ADR-273 |
| [ADR-266](ADR-266.md) | 提示词评测历史收敛为发布证据清单 | accepted |
| [ADR-267](ADR-267.md) | 任务详情收敛直播入口，保留带上下文的定位 | accepted |
| [ADR-268](ADR-268.md) | 统一三类版本管理的状态、草稿与原子回滚交互 | accepted |
| [ADR-269](ADR-269.md) | 任务详情按执行、调用和关联逐层展示 | accepted |
| [ADR-270](ADR-270.md) | 阶段报告使用独立提示词场景 | accepted |
| [ADR-271](ADR-271.md) | 三个辅助任务统一展示结果、来源和步骤 | accepted |
| [ADR-272](ADR-272.md) | 阶段报告以已结束授权样本进行受控真实 A/B | accepted |
| [ADR-273](ADR-273.md) | 总结等待态改为加载引导，不再展示下播速报 | accepted |
| [ADR-274](ADR-274.md) | 用户主动重检提前执行身份复核 | accepted |
| [ADR-275](ADR-275.md) | 实时主题跨越短暂空洞保持 3～5 分钟节奏 | accepted |
| [ADR-276](ADR-276.md) | 结算后的增益恢复仍为空按已完成的空识别处理 | accepted |
| [ADR-277](ADR-277.md) | 正式整场总结关联生成任务 | accepted_partially_superseded_by_ADR-280 |
| [ADR-278](ADR-278.md) | 历史下播总结投影同组与来源任务 | accepted |
| [ADR-279](ADR-279.md) | 查看任务进入同类筛选，最新任务与具体异常保留详情 | accepted_partially_superseded_by_ADR-281_and_ADR-282 |
| [ADR-280](ADR-280.md) | 正式整场总结底部不再提供生成任务入口 | accepted |
| [ADR-281](ADR-281.md) | AI 处理进度只显示错误统计，不展示具体错误条目 | accepted_partially_superseded_by_ADR-282 |
| [ADR-282](ADR-282.md) | 恢复总结状态提示并调整当前处理任务入口文案 | accepted |
| [ADR-283](ADR-283.md) | 逐字稿只在完整句末或不可跨越中断处分段 | accepted |
| [ADR-284](ADR-284.md) | 修复直播清单确认、过期分段结果与总结预算 | accepted |
| [ADR-285](ADR-285.md) | 下播总结使用模型供应商最大输出额度 | accepted_partially_superseded_by_ADR-287 |
| [ADR-286](ADR-286.md) | 调用策略保存后立即发布 | accepted |
| [ADR-287](ADR-287.md) | 所有提示词正式调用统一读取已发布模型设置 | accepted |
| [ADR-288](ADR-288.md) | 本地时间轴重建只消费完整报告输入 | accepted |
| [ADR-289](ADR-289.md) | 时间轴标题最多十五字且不以省略号显示 | accepted_amended_by_ADR-290 |
| [ADR-290](ADR-290.md) | 用户明确授权直接发布时间轴标题提示词 | accepted |
| [ADR-291](ADR-291.md) | 正式总结与离线部分报告统一按实际收尾状态触发 | accepted |
| [ADR-292](ADR-292.md) | 已发布聊天策略与下播总结三任务 | accepted |
| [ADR-293](ADR-293.md) | 新校对任务统一调用模型，按页签配置总结画像 | accepted |
| [ADR-294](ADR-294.md) | 统一展示用量与费用 | accepted |
| [ADR-295](ADR-295.md) | 直播分段与总结的失败恢复、平台复核与监控超时 | accepted |
| [ADR-296](ADR-296.md) | 已删除的历史录制退出音频补投 | accepted |
| [ADR-297](ADR-297.md) | 直播任务接续、下播总结请求和阅读状态 | proposed |
| [ADR-298](ADR-298.md) | 直播删除、接回与跨服务处理范围 | accepted |
| [ADR-299](ADR-299.md) | 直播阅读文案与离线回放阶段 | accepted |
| [ADR-300](ADR-300.md) | 直播业务巡检与站内异常通知 | accepted |
| [ADR-301](ADR-301.md) | 下播音视频时钟核验、总结完整性与待对账范围 | accepted |
| [ADR-302](ADR-302.md) | 直播异常的恢复证据、费用来源和处理入口 | accepted |
| [ADR-303](ADR-303.md) | 直播生成文案的站内巡检和原文核对 | accepted |
| [ADR-304](ADR-304.md) | 直播校对、语义分段的来源与优化范围 | accepted |
| [ADR-305](ADR-305.md) | 后台空闲开销与性能回归 | accepted |
| [ADR-306](ADR-306.md) | 直播时钟跳变、文字版本与下播发布 | accepted |
| [ADR-307](ADR-307.md) | 双平台身份复核与直播监控的浏览器等待和资源争用 | accepted |
| [ADR-308](ADR-308.md) | 逐字稿跨片连读与已确认的音频缺口 | accepted |
| [ADR-309](ADR-309.md) | 直接发布逐字稿语义分段 PT-026 V4 | accepted |
| [ADR-310](ADR-310.md) | 四层资料结构与按任务查阅 | accepted |
| [ADR-311](ADR-311.md) | 录制续租、分段过期和分章缺引的处理 | accepted |
| [ADR-312](ADR-312.md) | 统一导航、返回路径与需求追溯 | accepted |
| [ADR-313](ADR-313.md) | 多账号采集、回放缺口与直播处理 | accepted |
| [ADR-314](ADR-314.md) | 平台请求留痕、工程版本、研究证据与恢复 | accepted |
| [ADR-315](ADR-315.md) | Worker 逐实例安全发布、断点续接与积压追赶 | accepted_scope_only |
| [ADR-316](ADR-316.md) | 按实际交付判定任务成功，单列材料覆盖、恢复来源和评测结论 | accepted |
| [ADR-317](ADR-317.md) | 直播详情只读短总结和校对稿，时间轴独立回放 | accepted_scope_only |
| [ADR-318](ADR-318.md) | 封存音频在连续静音跳变两侧独立切分 | accepted_scope_only |
| [ADR-319](ADR-319.md) | 回放字幕一键开关与倍速精简 | accepted_scope_only |
| [ADR-320](ADR-320.md) | 单场 AI 处理进度与异常定位 | accepted_scope_only |
| [ADR-321](ADR-321.md) | 任务中心范围筛选、分类诊断与证据追溯 | accepted_scope_only |
| [ADR-322](ADR-322.md) | 录制过程诊断与多格式副本回收前移 | accepted_scope_only |
| [ADR-323](ADR-323.md) | 纯音频、剧场模式与本场重点收藏 | accepted_scope_only |
| [ADR-324](ADR-324.md) | 场次重点同步、备注和 A-B 循环 | accepted_scope_only |
| [ADR-325](ADR-325.md) | 播放器常用操作与更多选项 | accepted_scope_only |
| [ADR-326](ADR-326.md) | 已有功能简化与录制中换绑保护 | accepted_scope_only |
| [ADR-327](ADR-327.md) | 关场音频与独立录像互核 | accepted_scope_only |
| [ADR-328](ADR-328.md) | 下播总结的财经选材和原文核对 | accepted_scope_only |
| [ADR-329](ADR-329.md) | 直播阅读的原意与证据核对 | accepted_scope_only |
| [ADR-330](ADR-330.md) | 取消用户手动重做直播分析 | accepted_scope_only |
| [ADR-331](ADR-331.md) | 五场直播的单场真实评测与定向重算 | accepted_scope_only |
| [ADR-332](ADR-332.md) | 精简任务详情与模板目录的宽度操作 | accepted_scope_only |
| [ADR-333](ADR-333.md) | 简化 Web 时间与费用显示 | accepted_scope_only |
| [ADR-334](ADR-334.md) | 整场总结待补全与章节阅读 | accepted_scope_only |
| [ADR-335](ADR-335.md) | 直播续录时保留可回看区间 | accepted_scope_only |
| [ADR-336](ADR-336.md) | 系统设置八分区与运行规则生效范围 | accepted_scope_only |
| [ADR-337](ADR-337.md) | 本机多对话任务认领与资源排队 | accepted_scope_only |
| [ADR-338](ADR-338.md) | 同机开发验收、集成、发布核对与交接 | accepted_scope_only |
| [ADR-339](ADR-339.md) | 本机开发开工提示、遗留改动与只读看板 | accepted_scope_only |
| [ADR-340](ADR-340.md) | 已有对话接入和旧工作树保护 | accepted_scope_only |
| [ADR-341](ADR-341.md) | Mac 个人组网 HTTPS 入口 | accepted_scope_only |
| [ADR-342](ADR-342.md) | 私网开发交接及 CI 接收边界 | accepted_scope_only |
| [ADR-343](ADR-343.md) | 开发主线和唯一协调库交接 | accepted_scope_only |
| [ADR-344](ADR-344.md) | AMD64 采集器隔离与迁移期备份 | accepted_scope_only |
| [ADR-345](ADR-345.md) | 共享 Fake TEST 自动更新 | accepted_scope_only |
| [ADR-346](ADR-346.md) | AMD64 录制清单发布和单场恢复 | accepted_scope_only |
| [ADR-347](ADR-347.md) | 前序交付公开确认与待推记录 | accepted_scope_only |
| [ADR-348](ADR-348.md) | 已授权交付的限时自动恢复 | accepted_scope_only |
| [ADR-349](ADR-349.md) | 家庭服务器跨端资源准入 | accepted_scope_only |
| [ADR-350](ADR-350.md) | home-dev 直接推送 GitHub | accepted_scope_only |
| [ADR-351](ADR-351.md) | 两项目派单、脱敏回执与单写汇总 | accepted_scope_only |

新决策使用模板：背景、候选、选择、状态、约束、影响、迁移/回滚、验证证据、批准人及日期。不得用新增 ADR 默默覆盖用户确认。
