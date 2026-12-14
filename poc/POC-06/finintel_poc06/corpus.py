from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import datetime

from finintel_poc06.finance import FinanceTokenizer
from finintel_poc06.models import (
    ChunkRecord,
    EvalQuery,
    QueryFilter,
    RawChunk,
    parse_utc,
)

_FACT_DATA: tuple[tuple[str, str, str, str, str, str], ...] = (
    (
        "f001",
        "logic-001",
        "林衡",
        "bilibili",
        "2026-10-08T09:00:00+08:00",
        "贵州茅台（600519）公告显示，2026年一季度现金分红率提升至75.0%，拟每股派息28.6元。公司称将继续保持年度两次分红，并稳定渠道库存。",
    ),
    (
        "f002",
        "logic-002",
        "周砚",
        "douyin",
        "2026-10-09T09:00:00+08:00",
        "周砚观点：贵州茅台600519的75.0%分红率已经反映在股价里，若批价继续走弱，高股息并不能完全抵消估值风险。",
    ),
    (
        "f003",
        "logic-003",
        "顾岚",
        "bilibili",
        "2026-10-10T09:00:00+08:00",
        "宁德时代（300750）储能电池出货量同比增长72.0%，海外收入占比升至34.5%。公司预计新一代储能电芯在四季度量产。",
    ),
    (
        "f004",
        "logic-004",
        "陈策",
        "douyin",
        "2026-10-11T09:00:00+08:00",
        "陈策提醒：宁德时代300750储能出货增速亮眼，但应收账款周转天数由61天升至78天，需观察回款质量。",
    ),
    (
        "f005",
        "logic-005",
        "苏禾",
        "bilibili",
        "2026-10-12T09:00:00+08:00",
        "科创50指数ETF（588000）近十个交易日净流入42.6亿元，半导体权重贡献明显，基金份额创下年内新高。",
    ),
    (
        "f006",
        "logic-006",
        "唐宁",
        "douyin",
        "2026-10-13T09:00:00+08:00",
        "唐宁认为：588000的份额增长并非单边看多信号，当前科创50估值波动较大，追高资金可能放大回撤。",
    ),
    (
        "f007",
        "logic-007",
        "林衡",
        "bilibili",
        "2026-10-14T09:00:00+08:00",
        "平安银行（000001）三季度净息差为1.78%，较上半年下降6个基点；零售不良率环比改善，管理层强调风险定价。",
    ),
    (
        "f008",
        "logic-008",
        "周砚",
        "douyin",
        "2026-10-15T09:00:00+08:00",
        "周砚从平安银行000001报表观察到，存款成本下降快于资产收益，净息差压力四季度有望缓和，但拨备释放空间有限。",
    ),
    (
        "f009",
        "logic-009",
        "顾岚",
        "bilibili",
        "2026-10-16T09:00:00+08:00",
        "科创板人工智能计划：多家公司上调算力芯片资本开支，国产GPU订单能见度延长至2027年。政策强调自主可控，但盈利兑现仍需时间。",
    ),
    (
        "f010",
        "logic-010",
        "陈策",
        "douyin",
        "2026-10-17T09:00:00+08:00",
        "陈策提出不同判断：AI算力资本开支扩张可能挤压软件公司的自由现金流，国产GPU订单不等于利润，估值应先看现金流回报。",
    ),
    (
        "f011",
        "logic-011",
        "苏禾",
        "bilibili",
        "2026-10-18T09:00:00+08:00",
        "黄金与铜价同步走强，紫金矿业（601899）前三季度铜精矿产量为112.0万吨，同比增长8.5%，成本指引维持不变。",
    ),
    (
        "f012",
        "logic-012",
        "唐宁",
        "douyin",
        "2026-10-19T09:00:00+08:00",
        "黄金创新高不代表矿业股一定跟涨。自由现金流和资本开支纪律更关键，扩张过快会削弱铜价上涨带来的股东回报。",
    ),
    (
        "f013",
        "logic-013",
        "林衡",
        "bilibili",
        "2026-10-20T09:00:00+08:00",
        "消费以旧换新政策带动家电销量回升，美的集团（000333）空调线上零售额同比增长18.3%，但低端机型占比上升压低了平均售价。",
    ),
    (
        "f014",
        "logic-014",
        "周砚",
        "douyin",
        "2026-10-21T09:00:00+08:00",
        "周砚认为以旧换新存在需求前置：补贴拉动短期销量，却可能透支明年需求。投资家电龙头要区分销量增长与利润率变化。",
    ),
    (
        "f015",
        "logic-015",
        "顾岚",
        "bilibili",
        "2026-10-22T09:00:00+08:00",
        "房地产政策优化后核心城市成交改善，保利发展（600048）10月签约金额环比增长26.4%，但拿地仍集中于高能级城市。",
    ),
    (
        "f016",
        "logic-016",
        "陈策",
        "douyin",
        "2026-10-23T09:00:00+08:00",
        "陈策提示地产修复并不均衡：核心城市回暖不能代表全国销售，企业现金流和交付能力比单月签约金额更重要。",
    ),
    (
        "f017",
        "logic-017",
        "苏禾",
        "bilibili",
        "2026-10-24T09:00:00+08:00",
        "具身智能机器人进入工厂试点，核心零部件国产化率提升，但量产节奏取决于可靠性验证和单位成本下降，赛道仍处早期。",
    ),
    (
        "f018",
        "logic-018",
        "唐宁",
        "douyin",
        "2026-10-25T09:00:00+08:00",
        "机器人订单需要区分示范项目和商业复购。只有稳定交付、维护成本可控并形成续单，才能确认具身智能的盈利模式。",
    ),
    (
        "f019",
        "logic-019",
        "林衡",
        "bilibili",
        "2026-10-26T09:00:00+08:00",
        "北向资金连续七日净买入，主要流向高股息和电子板块；成交占比回升至12.4%，但单一资金流向不应替代基本面判断。",
    ),
    (
        "f020",
        "logic-020",
        "周砚",
        "douyin",
        "2026-10-27T09:00:00+08:00",
        "北向资金统计口径会随披露规则变化，短期净流入不能直接推导为外资长期看多。应结合持仓、估值和盈利预期判断。",
    ),
    (
        "f021",
        "logic-021",
        "顾岚",
        "bilibili",
        "2026-10-28T09:00:00+08:00",
        "新国九条后的分红约束提高，长期破净公司开始披露估值提升计划；自由现金流充足、资本开支稳定的企业更有能力提高股东回报。",
    ),
    (
        "f022",
        "logic-022",
        "陈策",
        "douyin",
        "2026-10-29T09:00:00+08:00",
        "新国九条强调提高上市公司质量，但强制分红不能替代盈利能力。若靠举债维持高分红，反而会增加财务风险。",
    ),
    (
        "f023",
        "logic-023",
        "苏禾",
        "bilibili",
        "2026-10-30T09:00:00+08:00",
        "十五五规划建议强调先进制造和绿色转型，低空经济、具身智能与储能被列入前瞻布局，地方配套政策将影响落地节奏。",
    ),
    (
        "f024",
        "logic-024",
        "唐宁",
        "douyin",
        "2026-10-31T09:00:00+08:00",
        "政策主题到业绩兑现之间通常存在时滞。低空经济等新产业仍需检查适航、订单和现金流，不能只因规划表述提高估值。",
    ),
    (
        "f025",
        "logic-025",
        "林衡",
        "bilibili",
        "2026-11-01T09:00:00+08:00",
        "招商银行（600036）零售客户总资产突破16.8万亿元，财富管理手续费收入同比增长12.6%，分红率维持在35.1%。",
    ),
    (
        "f026",
        "logic-026",
        "周砚",
        "douyin",
        "2026-11-02T09:00:00+08:00",
        "招商银行600036的高净值客户增长仍强，但存款定期化提高负债成本，财富管理收入恢复的持续性需观察。",
    ),
    (
        "f027",
        "logic-027",
        "顾岚",
        "bilibili",
        "2026-11-02T09:00:00+08:00",
        "比亚迪（002594）10月海外销量达到8.6万辆，同比增长131.0%，海外工厂爬坡带动出口均价提升，储能业务同步增长。",
    ),
    (
        "f028",
        "logic-028",
        "陈策",
        "douyin",
        "2026-11-03T09:00:00+08:00",
        "比亚迪002594海外扩张进入重资产阶段，建厂和渠道投入增加折旧与销售费用，短期利润率可能承压。",
    ),
    (
        "f029",
        "logic-029",
        "苏禾",
        "bilibili",
        "2026-11-04T09:00:00+08:00",
        "隆基绿能（601012）BC电池量产效率达到27.3%，组件出货环比增长19.8%，公司计划继续压缩落后产能。",
    ),
    (
        "f030",
        "logic-030",
        "唐宁",
        "douyin",
        "2026-11-05T09:00:00+08:00",
        "光伏技术升级不必然带来利润修复，若行业产能出清缓慢，BC电池效率优势可能被价格战抵消。",
    ),
    (
        "f031",
        "logic-031",
        "林衡",
        "bilibili",
        "2026-11-06T09:00:00+08:00",
        "中芯国际（688981）将2026年资本开支指引上调至75亿美元，成熟制程产能利用率回升至92.4%，扩产仍以客户需求为前提。",
    ),
    (
        "f032",
        "logic-032",
        "周砚",
        "douyin",
        "2026-11-07T09:00:00+08:00",
        "中芯国际688981的资本开支增加意味着折旧压力后移，产能利用率改善虽积极，但设备周转和客户验证决定回报。",
    ),
    (
        "f033",
        "logic-033",
        "顾岚",
        "bilibili",
        "2026-11-08T09:00:00+08:00",
        "恒瑞医药（600276）创新药收入占比达到52.6%，两款新药进入医保谈判，研发费用同比增长14.2%。",
    ),
    (
        "f034",
        "logic-034",
        "陈策",
        "douyin",
        "2026-11-09T09:00:00+08:00",
        "恒瑞医药600276创新药占比提升改善收入结构，但医保降价会影响放量后的单价，需跟踪实际销售兑现。",
    ),
    (
        "f035",
        "logic-035",
        "苏禾",
        "bilibili",
        "2026-11-10T09:00:00+08:00",
        "三一重工（600031）10月挖掘机销量同比增长9.4%，海外收入占比39.7%，电动化产品毛利率高于传统机型。",
    ),
    (
        "f036",
        "logic-036",
        "唐宁",
        "douyin",
        "2026-11-11T09:00:00+08:00",
        "工程机械复苏需要区分国内更新周期和海外补库，销量回升若伴随应收账款增加，现金流质量仍要复核。",
    ),
    (
        "f037",
        "logic-037",
        "林衡",
        "bilibili",
        "2026-11-12T09:00:00+08:00",
        "工业富联（601138）AI服务器收入同比增长58.0%，云计算业务成为主要增量，公司预计明年继续扩充液冷产能。",
    ),
    (
        "f038",
        "logic-038",
        "周砚",
        "douyin",
        "2026-11-13T09:00:00+08:00",
        "工业富联601138的AI服务器增长高度依赖少数大客户，客户资本开支波动和毛利率偏低是主要风险。",
    ),
    (
        "f039",
        "logic-039",
        "顾岚",
        "bilibili",
        "2026-11-14T09:00:00+08:00",
        "长江电力（600900）承诺2026年至2030年分红率不低于70.0%，来水改善令三季度发电量同比增长11.2%。",
    ),
    (
        "f040",
        "logic-040",
        "陈策",
        "douyin",
        "2026-11-15T09:00:00+08:00",
        "长江电力600900的稳定分红来自水电现金流，但来水波动与利率变化会影响估值，不能把发电增长线性外推。",
    ),
    (
        "f041",
        "logic-041",
        "苏禾",
        "bilibili",
        "2026-11-16T09:00:00+08:00",
        "海康威视（002415）海外收入占比升至31.2%，创新业务收入同比增长24.5%，公司继续控制政府端应收款。",
    ),
    (
        "f042",
        "logic-042",
        "唐宁",
        "douyin",
        "2026-11-17T09:00:00+08:00",
        "海康威视002415海外业务增长伴随地缘和合规风险，创新业务需要验证规模效应而非只看收入增速。",
    ),
    (
        "f043",
        "logic-043",
        "林衡",
        "bilibili",
        "2026-11-18T09:00:00+08:00",
        "药明康德（603259）在手订单同比增长22.0%，新分子业务贡献提升，公司维持全年自由现金流指引。",
    ),
    (
        "f044",
        "logic-044",
        "周砚",
        "douyin",
        "2026-11-19T09:00:00+08:00",
        "药明康德603259订单增长改善可见度，但海外监管和客户融资环境仍是估值折价因素，应关注订单转化率。",
    ),
    (
        "f045",
        "logic-045",
        "顾岚",
        "bilibili",
        "2026-11-20T09:00:00+08:00",
        "中国平安（601318）前三季度新业务价值同比增长19.4%，代理人产能改善，综合偿付能力充足率保持稳定。",
    ),
    (
        "f046",
        "logic-046",
        "陈策",
        "douyin",
        "2026-11-21T09:00:00+08:00",
        "中国平安601318新业务价值恢复由渠道改革和产品结构共同推动，持续性与长端利率有关，单季改善不宜过度外推。",
    ),
    (
        "f047",
        "logic-047",
        "苏禾",
        "bilibili",
        "2026-11-22T09:00:00+08:00",
        "东方财富（300059）基金销售额环比增长28.5%，证券业务市占率提升，但市场成交低迷会影响佣金和广告收入。",
    ),
    (
        "f048",
        "logic-048",
        "唐宁",
        "douyin",
        "2026-11-23T09:00:00+08:00",
        "东方财富300059的流量优势需要转化为更稳定的付费收入，市场波动会放大业绩弹性，估值应预留周期折价。",
    ),
)

_DUPLICATES: tuple[tuple[str, str, str, str, str], ...] = (
    ("d001", "logic-001", "林衡", "douyin", "2026-10-09T09:00:00+08:00"),
    ("d002", "logic-002", "周砚", "bilibili", "2026-10-10T09:00:00+08:00"),
    ("d003", "logic-003", "顾岚", "douyin", "2026-10-11T09:00:00+08:00"),
    ("d004", "logic-004", "陈策", "bilibili", "2026-10-12T09:00:00+08:00"),
    ("d005", "logic-005", "苏禾", "douyin", "2026-10-13T09:00:00+08:00"),
    ("d006", "logic-006", "唐宁", "bilibili", "2026-10-14T09:00:00+08:00"),
    ("d007", "logic-007", "林衡", "douyin", "2026-10-15T09:00:00+08:00"),
    ("d008", "logic-008", "周砚", "bilibili", "2026-10-16T09:00:00+08:00"),
)

_DISTRACTORS: tuple[tuple[str, str, str, str, str, str, str], ...] = (
    (
        "x001",
        "logic-future",
        "林衡",
        "bilibili",
        "2026-10-05T09:00:00+08:00",
        "2026-12-05T09:00:00+08:00",
        "贵州茅台600519十二月补充公告：年度特别分红率提高到85%，该信息在十二月才可得，不得穿越十一月截止日。",
    ),
    (
        "x002",
        "logic-wrong-creator",
        "顾岚",
        "bilibili",
        "2026-10-09T09:00:00+08:00",
        "2026-10-09T09:00:00+08:00",
        "顾岚补充记录：600519分红率75%但不能把它归到林衡名下，强约束过滤必须排除这条记录。",
    ),
)


def _q(
    query_id: str,
    text: str,
    gold: str | tuple[str, ...],
    kind: str,
    *,
    creators: tuple[str, ...] = (),
    platforms: tuple[str, ...] = (),
    published_from: str | None = None,
    published_to: str | None = None,
    as_of: str | None = None,
) -> EvalQuery:
    gold_ids = (gold,) if isinstance(gold, str) else gold
    return EvalQuery(
        query_id=query_id,
        text=text,
        gold_logical_ids=gold_ids,
        kind=kind,
        filters=QueryFilter(
            creators=creators,
            platforms=platforms,
            published_from=parse_utc(published_from) if published_from else None,
            published_to=parse_utc(published_to) if published_to else None,
            as_of=parse_utc(as_of) if as_of else None,
        ),
    )


def evaluation_queries() -> tuple[EvalQuery, ...]:
    queries = [
        _q("code-01", "贵州茅台600519的分红率和每股派息", "logic-001", "exact_code"),
        _q("code-02", "周砚如何评价600519的估值风险", "logic-002", "exact_code"),
        _q("code-03", "宁德时代300750储能出货增速", "logic-003", "exact_code"),
        _q("code-04", "宁德时代300750应收账款周转天数", "logic-004", "exact_code"),
        _q("code-05", "科创50ETF 588000近十日净流入", "logic-005", "exact_code"),
        _q("code-06", "588000份额增长为什么不是单边看多", "logic-006", "exact_code"),
        _q("code-07", "平安银行000001三季度净息差", "logic-007", "exact_code"),
        _q("code-08", "平安银行000001存款成本和拨备空间", "logic-008", "exact_code"),
        _q("code-09", "紫金矿业601899铜精矿产量", "logic-011", "exact_code"),
        _q("code-10", "美的集团000333空调零售额和平均售价", "logic-013", "exact_code"),
        _q("code-11", "保利发展600048十月签约金额", "logic-015", "exact_code"),
        _q("code-12", "招商银行600036零售客户总资产", "logic-025", "exact_code"),
        _q("code-13", "比亚迪002594十月海外销量", "logic-027", "exact_code"),
        _q("code-14", "隆基绿能601012 BC电池效率", "logic-029", "exact_code"),
        _q("code-15", "中芯国际688981 2026年资本开支", "logic-031", "exact_code"),
        _q("code-16", "恒瑞医药600276创新药收入占比", "logic-033", "exact_code"),
        _q("code-17", "三一重工600031挖掘机销量", "logic-035", "exact_code"),
        _q("code-18", "工业富联601138 AI服务器收入", "logic-037", "exact_code"),
        _q("code-19", "长江电力600900分红承诺", "logic-039", "exact_code"),
        _q("code-20", "海康威视002415海外收入占比", "logic-041", "exact_code"),
        _q("code-21", "药明康德603259在手订单增长", "logic-043", "exact_code"),
        _q("code-22", "中国平安601318新业务价值增长", "logic-045", "exact_code"),
        _q("code-23", "东方财富300059基金销售额", "logic-047", "exact_code"),
        _q("code-24", "周砚如何看待工业富联601138客户集中风险", "logic-038", "exact_code"),
        _q("num-01", "哪家公司把2026年一季度现金分红率提高到75%？", "logic-001", "number"),
        _q("num-02", "哪份材料提到28.6元每股派息？", "logic-001", "number"),
        _q("num-03", "哪条记录提到储能电池出货同比增长72%？", "logic-003", "number"),
        _q("num-04", "哪家公司海外收入占比达到34.5%？", "logic-003", "number"),
        _q("num-05", "588000近十个交易日净流入42.6亿元是哪条记录？", "logic-005", "number"),
        _q("num-06", "平安银行三季度净息差1.78%的记录", "logic-007", "number"),
        _q("num-07", "美的空调线上零售额增长18.3%的记录", "logic-013", "number"),
        _q("num-08", "保利发展10月签约金额环比增长26.4%", "logic-015", "number"),
        _q("num-09", "招商银行分红率35.1%的记录", "logic-025", "number"),
        _q("num-10", "比亚迪10月海外销量8.6万辆", "logic-027", "number"),
        _q("num-11", "隆基BC电池量产效率27.3%", "logic-029", "number"),
        _q("num-12", "中芯国际资本开支75亿美元", "logic-031", "number"),
        _q("num-13", "长江电力承诺分红率不低于70%", "logic-039", "number"),
        _q("num-14", "海康威视创新业务收入增长24.5%", "logic-041", "number"),
        _q("num-15", "东方财富基金销售额环比增长28.5%", "logic-047", "number"),
        _q("num-16", "工业富联AI服务器收入增长58%", "logic-037", "number"),
        _q("sem-01", "白酒龙头把季度现金回报提高到了什么水平", "logic-001", "paraphrase"),
        _q("sem-02", "电池巨头储能出货增速和海外收入占比", "logic-003", "paraphrase"),
        _q("sem-03", "宽基半导体指数基金最近吸金多少", "logic-005", "paraphrase"),
        _q("sem-04", "股份制银行三季度息差下降了多少", "logic-007", "paraphrase"),
        _q("sem-05", "矿业公司铜精矿产量和成本指引", "logic-011", "paraphrase"),
        _q("sem-06", "家电龙头受补贴拉动后的零售增长情况", "logic-013", "paraphrase"),
        _q("sem-07", "核心城市地产企业十月销售恢复得怎样", "logic-015", "paraphrase"),
        _q("sem-08", "人形机器人进入工厂后最大的量产障碍", "logic-017", "paraphrase"),
        _q("sem-09", "提高上市公司分红后哪些公司更有能力回报股东", "logic-021", "paraphrase"),
        _q("sem-10", "银行零售客户资产规模和财富管理收入", "logic-025", "paraphrase"),
        _q("sem-11", "电动车企业海外销量和当地建厂带来的费用压力", "logic-028", "paraphrase"),
        _q("sem-12", "光伏新电池技术的转换效率和出货变化", "logic-029", "paraphrase"),
        _q("sem-13", "晶圆代工厂扩产是否会带来折旧压力", "logic-032", "paraphrase"),
        _q("sem-14", "创新药收入占比和医保谈判的影响", "logic-033", "paraphrase"),
        _q("sem-15", "工程机械月度销量回升要看什么现金流指标", "logic-036", "paraphrase"),
        _q("sem-16", "AI服务器高增长对单一客户的依赖风险", "logic-038", "paraphrase"),
        _q("sem-17", "水电企业高分红承诺与来水波动的矛盾", "logic-039", "paraphrase"),
        _q("sem-18", "安防企业海外业务的地缘和合规风险", "logic-042", "paraphrase"),
        _q("sem-19", "医药外包公司订单可见度与海外监管", "logic-044", "paraphrase"),
        _q("sem-20", "保险公司新业务价值改善能否持续", "logic-046", "paraphrase"),
        _q("sem-21", "互联网券商成交低迷会怎样影响收入", "logic-047", "paraphrase"),
        _q("sem-22", "低空经济规划到业绩之间为什么会存在时滞", "logic-024", "paraphrase"),
        _q("sem-23", "强制分红如果靠举债会不会增加风险", "logic-022", "paraphrase"),
        _q("sem-24", "黄金创新高时为什么还要看矿业公司的自由现金流", "logic-012", "paraphrase"),
        _q(
            "cmp-01",
            "两位博主对贵州茅台高分红和估值风险有哪些分歧",
            ("logic-001", "logic-002"),
            "cross_blogger",
            creators=("林衡", "周砚"),
        ),
        _q(
            "cmp-02",
            "比较对宁德时代储能增长和回款质量的不同判断",
            ("logic-003", "logic-004"),
            "cross_blogger",
            creators=("顾岚", "陈策"),
        ),
        _q(
            "cmp-03",
            "资金流看多与估值回撤风险如何评价科创50",
            ("logic-005", "logic-006"),
            "cross_blogger",
            creators=("苏禾", "唐宁"),
        ),
        _q(
            "cmp-04",
            "平安银行息差改善和拨备空间有哪些争议",
            ("logic-007", "logic-008"),
            "cross_blogger",
            creators=("林衡", "周砚"),
        ),
        _q(
            "cmp-05",
            "AI资本开支与软件现金流之间两位博主怎么看",
            ("logic-009", "logic-010"),
            "cross_blogger",
            creators=("顾岚", "陈策"),
        ),
        _q(
            "cmp-06",
            "铜价上涨是否必然利好矿业股，两位博主有何判断",
            ("logic-011", "logic-012"),
            "cross_blogger",
            creators=("苏禾", "唐宁"),
        ),
        _q(
            "cmp-07",
            "以旧换新拉动家电销量的短期和长期影响",
            ("logic-013", "logic-014"),
            "cross_blogger",
            creators=("林衡", "周砚"),
        ),
        _q(
            "cmp-08",
            "地产单月签约回暖与企业现金流风险的对比",
            ("logic-015", "logic-016"),
            "cross_blogger",
            creators=("顾岚", "陈策"),
        ),
        _q(
            "cmp-09",
            "具身智能量产可靠性和商业复购的观点对照",
            ("logic-017", "logic-018"),
            "cross_blogger",
            creators=("苏禾", "唐宁"),
        ),
        _q(
            "cmp-10",
            "北向资金短期流入能否证明长期看多",
            ("logic-019", "logic-020"),
            "cross_blogger",
            creators=("林衡", "周砚"),
        ),
        _q(
            "cmp-11",
            "提高股东回报是否需要充足自由现金流",
            ("logic-021", "logic-022"),
            "cross_blogger",
            creators=("顾岚", "陈策"),
        ),
        _q(
            "cmp-12",
            "十五五产业方向和低空经济业绩兑现时滞",
            ("logic-023", "logic-024"),
            "cross_blogger",
            creators=("苏禾", "唐宁"),
        ),
        _q(
            "flt-01",
            "截至2026-10-20，林衡对贵州茅台分红的看法",
            "logic-001",
            "filter_as_of",
            creators=("林衡",),
            as_of="2026-10-20T12:00:00+08:00",
        ),
        _q(
            "flt-02",
            "截至2026-11-05，陈策对宁德时代回款的判断",
            "logic-004",
            "filter_as_of",
            creators=("陈策",),
            as_of="2026-11-05T12:00:00+08:00",
        ),
        _q(
            "flt-03",
            "苏禾在2026-10-20前关于科创50资金流的观点",
            "logic-005",
            "filter_as_of",
            creators=("苏禾",),
            published_to="2026-10-20T23:59:59+08:00",
            as_of="2026-10-20T23:59:59+08:00",
        ),
        _q(
            "flt-04",
            "陈策只谈AI算力现金流的记录",
            "logic-010",
            "filter_as_of",
            creators=("陈策",),
        ),
        _q(
            "flt-05",
            "苏禾谈机器人产业早期量产风险",
            "logic-017",
            "filter_as_of",
            creators=("苏禾",),
        ),
        _q(
            "flt-06",
            "陈策对强制分红和举债的看法",
            "logic-022",
            "filter_as_of",
            creators=("陈策",),
        ),
        _q(
            "flt-07",
            "仅看B站，截至2026-11-10关于中芯国际资本开支的记录",
            "logic-031",
            "filter_as_of",
            platforms=("bilibili",),
            published_to="2026-11-10T23:59:59+08:00",
            as_of="2026-11-10T23:59:59+08:00",
        ),
        _q(
            "flt-08",
            "仅看抖音，工业富联客户集中风险",
            "logic-038",
            "filter_as_of",
            platforms=("douyin",),
        ),
        _q(
            "flt-09",
            "2026年10月10日至10月31日之间的北向资金观点",
            ("logic-019", "logic-020"),
            "filter_as_of",
            published_from="2026-10-10T00:00:00+08:00",
            published_to="2026-10-31T23:59:59+08:00",
        ),
        _q(
            "flt-10",
            "截至2026-11-01，贵州茅台全部已可得观点，排除未来披露",
            ("logic-001", "logic-002"),
            "filter_as_of",
            creators=("林衡", "周砚"),
            as_of="2026-11-01T23:59:59+08:00",
        ),
        _q(
            "flt-11",
            "顾岚2026年10月20日以后关于地产销售的观点",
            "logic-015",
            "filter_as_of",
            creators=("顾岚",),
            published_from="2026-10-20T00:00:00+08:00",
        ),
        _q(
            "flt-12",
            "截至2026-11-15，顾岚关于分红约束的意见",
            "logic-021",
            "filter_as_of",
            creators=("顾岚",),
            as_of="2026-11-15T23:59:59+08:00",
        ),
        _q("pol-01", "以旧换新政策对家电需求有什么副作用", "logic-014", "policy_term"),
        _q("pol-02", "北向资金披露口径变化如何理解", "logic-020", "policy_term"),
        _q(
            "pol-03",
            "新国九条对长期破净公司的估值提升计划有什么要求",
            "logic-021",
            "policy_term",
        ),
        _q("pol-04", "十五五规划建议关注哪些新产业", "logic-023", "policy_term"),
        _q("pol-05", "低空经济商业化前要检查哪些条件", "logic-024", "policy_term"),
        _q("pol-06", "自由现金流为什么会影响AI软件公司估值", "logic-010", "policy_term"),
        _q("pol-07", "具身智能怎样从示范项目变成商业复购", "logic-018", "policy_term"),
        _q("pol-08", "现金分红率提高是否一定利好白酒估值", "logic-002", "policy_term"),
    ]
    if len(queries) != 96:
        raise AssertionError(f"expected 96 evaluation queries, got {len(queries)}")
    return tuple(queries)


def _seed_chunks() -> list[RawChunk]:
    chunks: list[RawChunk] = []
    for fact_id, logical_id, creator, platform, published_at, body in _FACT_DATA:
        timestamp = parse_utc(published_at)
        chunks.append(
            RawChunk(
                chunk_id=fact_id,
                logical_content_id=logical_id,
                source_content_id=f"source-{fact_id}",
                creator=creator,
                platform=platform,
                published_at=timestamp,
                available_at=timestamp,
                body=body,
            )
        )
    logical_bodies = {
        logical_id: body
        for fact_id, logical_id, _, _, _, body in _FACT_DATA
        if fact_id in {f"f{i:03d}" for i in range(1, 9)}
    }
    for duplicate_id, logical_id, creator, platform, published_at in _DUPLICATES:
        timestamp = parse_utc(published_at)
        chunks.append(
            RawChunk(
                chunk_id=duplicate_id,
                logical_content_id=logical_id,
                source_content_id=f"source-{duplicate_id}",
                creator=creator,
                platform=platform,
                published_at=timestamp,
                available_at=timestamp,
                body=logical_bodies[logical_id],
            )
        )
    for (
        chunk_id,
        logical_id,
        creator,
        platform,
        published_at,
        available_at,
        body,
    ) in _DISTRACTORS:
        chunks.append(
            RawChunk(
                chunk_id=chunk_id,
                logical_content_id=logical_id,
                source_content_id=f"source-{chunk_id}",
                creator=creator,
                platform=platform,
                published_at=parse_utc(published_at),
                available_at=parse_utc(available_at),
                body=body,
            )
        )
    return chunks


_FILLER_SUBJECTS = (
    "城商行资产质量",
    "工业自动化订单",
    "储能系统集成",
    "创新药临床进度",
    "通用设备出口",
    "消费电子库存",
    "航运运价",
    "光伏辅材",
    "化工新材料",
    "电力设备招标",
    "汽车零部件",
    "数据中心液冷",
)
_FILLER_METRICS = (
    "收入增速",
    "订单变化",
    "毛利率",
    "存货周转",
    "经营现金流",
    "产能利用率",
    "客户数量",
    "应收账款",
    "费用率",
    "资本开支",
)
_FILLER_DIRECTIONS = (
    "环比小幅改善",
    "同比保持稳定",
    "短期仍有压力",
    "呈现季节性波动",
    "需要继续观察",
    "出现结构分化",
    "较上期有所回升",
    "低于年初预期",
)
_FILLER_BACKGROUNDS = (
    "下游补库节奏偏慢",
    "原材料价格波动收窄",
    "海外需求存在不确定性",
    "行业竞争格局趋于稳定",
    "渠道库存逐步正常化",
    "企业加强现金回款管理",
    "新产品仍处验证阶段",
    "政策传导需要时间",
)


def _filler_chunk(index: int) -> RawChunk:
    digest = hashlib.sha256(f"finintel-poc06-filler:{index}".encode()).digest()
    subject = _FILLER_SUBJECTS[digest[0] % len(_FILLER_SUBJECTS)]
    metric = _FILLER_METRICS[digest[1] % len(_FILLER_METRICS)]
    direction = _FILLER_DIRECTIONS[digest[2] % len(_FILLER_DIRECTIONS)]
    background = _FILLER_BACKGROUNDS[digest[3] % len(_FILLER_BACKGROUNDS)]
    creator = ("行业观察甲", "行业观察乙", "行业观察丙", "行业观察丁")[digest[5] % 4]
    platform = ("bilibili", "douyin")[digest[6] % 2]
    timestamp = parse_utc(
        datetime.fromisoformat(
            f"2026-{1 + digest[7] % 9:02d}-{1 + digest[8] % 27:02d}T10:00:00+08:00"
        ).isoformat()
    )
    body = (
        f"合成填充样本{f'{index:05d}'}：本季度{subject}的{metric}{direction}，"
        f"主要背景是{background}。该记录仅用于检索规模与索引性能测试，不代表真实公司公告或博主观点。"
    )
    return RawChunk(
        chunk_id=f"fill-{index:05d}",
        logical_content_id=f"logic-fill-{index:05d}",
        source_content_id=f"source-fill-{index:05d}",
        creator=creator,
        platform=platform,
        published_at=timestamp,
        available_at=timestamp,
        body=body,
    )


def prepare_corpus(total_chunks: int = 10_000) -> tuple[ChunkRecord, ...]:
    if total_chunks < len(_seed_chunks()):
        raise ValueError(f"total_chunks must be at least {len(_seed_chunks())}")
    tokenizer = FinanceTokenizer()
    raw = _seed_chunks()
    raw.extend(_filler_chunk(index) for index in range(total_chunks - len(raw)))
    prepared: list[ChunkRecord] = []
    for item in raw:
        prepared.append(
            ChunkRecord(
                chunk_id=item.chunk_id,
                logical_content_id=item.logical_content_id,
                source_content_id=item.source_content_id,
                creator=item.creator,
                platform=item.platform,
                published_at=item.published_at,
                available_at=item.available_at,
                body=item.body,
                segmented_text=tokenizer.segmented_text(item.body),
                exact_tokens=tokenizer.exact_tokens(item.body),
            )
        )
    return tuple(prepared)


def dataset_manifest(chunks: tuple[ChunkRecord, ...]) -> dict[str, object]:
    queries = evaluation_queries()

    def filter_payload(query: EvalQuery) -> dict[str, object]:
        payload = asdict(query.filters)
        return {
            key: value.isoformat() if isinstance(value, datetime) else value
            for key, value in payload.items()
        }

    payload = {
        "chunks": [
            {
                "id": chunk.chunk_id,
                "logical_content_id": chunk.logical_content_id,
                "source_content_id": chunk.source_content_id,
                "creator": chunk.creator,
                "platform": chunk.platform,
                "published_at": chunk.published_at.isoformat(),
                "available_at": chunk.available_at.isoformat(),
                "body": chunk.body,
                "exact_tokens": list(chunk.exact_tokens),
            }
            for chunk in chunks
        ],
        "queries": [
            {
                "id": query.query_id,
                "text": query.text,
                "gold_logical_ids": list(query.gold_logical_ids),
                "kind": query.kind,
                "filters": filter_payload(query),
            }
            for query in queries
        ],
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    kinds: dict[str, int] = {}
    for query in queries:
        kinds[query.kind] = kinds.get(query.kind, 0) + 1
    return {
        "schema": "finintel.poc06.synthetic-dataset.v1",
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "chunk_count": len(chunks),
        "logical_content_count": len({chunk.logical_content_id for chunk in chunks}),
        "source_publication_count": len(chunks),
        "query_count": len(queries),
        "query_kinds": kinds,
        "synthetic_only": True,
        "duplicate_publication_pairs": len(_DUPLICATES),
        "seed_chunks": len(_seed_chunks()),
        "filler_chunks": len(chunks) - len(_seed_chunks()),
    }
