"""生成文案只读巡检，使用合成文本和脱离真实场次的阅读用例。"""

import pytest

from finintel.editorial_quality import inspect_copy


@pytest.mark.parametrize(
    ("title", "body", "reasons"),
    [
        ("本窗小结", "博主延续上一窗的比较。", ["window"]),
        ("会谈", "窗口延续会谈稳市表述的逐条重申。", ["window"]),
        ("问答", "窗口内主播提到新的政策窗口。", ["window", "speaker"]),
        ("评论", "全窗为口述观点与设问，未给出可核验口径或具体标的。", ["window", "checklist"]),
        ("衔接", "所转为对前一窗口已出现内容的重复。", ["window"]),
        ("小结", "窗口前半段主要是生活闲聊，后半段回到主线。", ["window"]),
        ("比喻", "这与前窗“观望”的比喻一致。", ["window"]),
        ("主播回应", "按主播的看法，暂时观望。随后主播回答提问。", ["speaker"]),
        ("互动", "直播中主播回复读者。", ["speaker"]),
        ("互动", "网友感谢主播回答自己的问题。", ["speaker"]),
        ("提问", "有观众感谢主播解读市场行情。", ["speaker"]),
        ("观点", "这只是主播对市场的总体判断。", ["speaker"]),
        ("详述｜主播判断｜市场预期", "市场或有反应。", ["speaker"]),
        (
            "放量",
            "本窗主播提到放量，未给出具体指数、标的或口径。",
            [
                "window",
                "speaker",
                "checklist",
            ],
        ),
        ("稳市", "未新增来源、发布方、数据或生效安排，也无个股、数字或时间口径。", ["checklist"]),
        ("询价", "博主讨论询价，未说明消息原文、发布方、具体对象或生效安排。", ["checklist"]),
        ("问答", "多为寒暄性提示与口语重复，未给出书名、数字或数据来源。", ["checklist"]),
        ("问答", "回顾读者提问，无实质信息。", ["checklist"]),
        ("互动", "无实质财经信息。", ["checklist"]),
        ("互动", "未涉及具体证券或财经数据。", ["checklist"]),
        ("互动", "未涉及证券或财经数据。", ["checklist"]),
        ("互动", "未涉及具体证券、数据或预测。", ["checklist"]),
        ("互动", "未提及具体标的、政策或数据。", ["checklist"]),
        ("互动", "未涉及具体证券、数据、来源或任何可核验口径。", ["checklist"]),
        ("互动", "无具体数据口径或可核验引文。", ["checklist"]),
        (
            "延续",
            "本窗未说明放量的具体标的、时段或幅度，属前述读稿话题的延续与口头互动。",
            [
                "window",
                "checklist",
            ],
        ),
        (
            "原文",
            "博主重申立场。整窗为读者互动，未涉及具体证券、可核验口径或数字。",
            [
                "window",
                "checklist",
            ],
        ),
        ("", "主播提出质疑：未给出数据、来源或口径。", ["speaker"]),
        (
            "",
            "本窗主播在09:30指出: 未给出数据、来源或口径，也无个股、数字或时间口径。",
            [
                "window",
                "speaker",
            ],
        ),
        ("", "本窗口未说明放量的具体标的、时段或幅度，因此博主建议等待确认。", ["window"]),
    ],
)
def test_reasons_are_deduplicated_and_ordered(title: str, body: str, reasons: list[str]) -> None:
    assert inspect_copy([(title, body)]) == [(0, reason) for reason in reasons]


@pytest.mark.parametrize(
    "body",
    [
        "窗口指导涉及证券交易。政策窗口期未结束。本窗口内交易暂停。",
        "上一个窗口期仍可申报。交易所延续上一窗口的申报规则。窗口延续至下周。",
        "本窗户采用双层玻璃。全窗玻璃需要更换。整窗框架可拆卸。",
        "博主关上窗。车前窗要换玻璃。交易窗口内博主暂停委托。",
        "其他主播称可能下跌，博主未确认。某位主播表示，另一位主播并不赞同。",
        "其他平台的主播和新闻主播讨论主播行业。须按主播行业的规定执行。",
        "主播职业培训、主播岗位与主播收入。主播们正在招聘助理。",
        "公司未给出数据、来源或口径。公司未提供数据来源，未明确分红日期。",
        "公司未涉及证券或财经数据。该企业的公开回应中，未提及具体标的、政策或数据。",
        "假设未涉及证券或财经数据，须另行核实。发行人表示，未涉及具体证券、数据或预测。",
        "若本次答复没有依据，未提及具体标的、政策或数据。博主提醒存在风险，未涉及证券或财经数据。",
        "窗口前半段仍可申报，剩余时间仅允许撤回申请。",
        "这不是主播对交易的建议。博主转述其他主播的看法。",
        "网友感谢其他主播。观众感谢新闻主播。粉丝感谢主播行业协会。",
        "公司最新公告无实质信息。未涉及具体证券或财经数据，因此博主提出质疑。",
        "博主说明：无实质财经信息。若无实质信息，不应作交易判断。",
        "公司发布公告，未给出数据、来源或口径，因此博主不采信。",
        "博主提醒：未给出消息来源、发布时间或文件，也未给出数量、单位或口径。",
        "博主称公司未披露利润，若未给出数据或来源，暂不采信。",
        "未确认数据、口径及来源。未说明币种和单位。未给出具体证券代码、交易价格或时间。",
        "未给出证券名称、数量或单位，因此博主提出质疑。",
        "博主回应：“主播曾说“买入”。主播不同意，本窗不重复。”",
        "博主引用「主播说「本窗」。主播回应，未给出数据、来源或口径。",
        "“全窗”。「主播」。『本窗』。《主播》。‘上窗’。'主播'。\"未给出数据、来源或口径。\"",
    ],
)
def test_legitimate_business_terms_and_quotes_are_ignored(body: str) -> None:
    assert inspect_copy([("", body)]) == []


@pytest.mark.parametrize(
    ("title", "prefix"),
    [
        ("逐字稿摘录", ""),
        ("逐字稿摘录（主题待重建）", ""),
        ("逐字稿原文", ""),
        ("分章补充 · 原文摘录", ""),
        ("回购预期；逐字稿摘录（主题待重建）", ""),
        ("话题; 分章补充 · 逐字稿原文", ""),
        ("", "原文摘录："),
        ("", "模型总结未完成，以下按原文顺序保留本窗逐字稿："),
    ],
)
def test_raw_excerpt_is_never_inspected(title: str, prefix: str) -> None:
    raw = prefix + "本窗主播说了什么，未给出数据、来源或口径。"
    assert inspect_copy([(title, raw), (title, raw)]) == []


def test_quotes_do_not_hide_an_issue_outside_the_quote() -> None:
    assert inspect_copy([("", "博主说：“本窗未说明标的。”随后主播回应。")]) == [(0, "speaker")]


def test_mixed_excerpt_heading_protects_the_entire_merged_entry() -> None:
    # 旧版会分别对标题和正文去重，不能假定两边的分号分段一一对应。
    title = "；".join(["小结"] * 6 + ["逐字稿摘录（主题待重建）"])
    body = "；".join(["直播中主播谈本窗。"] * 13)
    assert inspect_copy([(title, body)]) == []


def test_long_sentence_and_whole_body_only_flag_later_blocks() -> None:
    sentence = "博主介绍了交易所优化资本市场流动性保障机制的具体做法。"
    paragraph = "成交放量。港股下午休市。"
    blocks = [
        ("初次", sentence),
        ("另一话题", paragraph),
        ("再谈", "接着谈及稳市。" + sentence + sentence),
        ("换标题", "成交放量。\n港股下午休市。"),
        ("", sentence),
    ]
    before = blocks.copy()
    assert inspect_copy(blocks) == [(2, "repeat"), (3, "repeat"), (4, "repeat")]
    assert blocks == before
    assert inspect_copy([("", sentence * 3)]) == [(0, "repeat")]
    assert inspect_copy([("", "博主介绍科技公司如何进行长期研发投入。" * 2)]) == [(0, "repeat")]
    assert inspect_copy([("", paragraph + "\n" + paragraph)]) == [(0, "repeat")]
    assert inspect_copy([("", sentence), ("", ""), ("", ""), ("", sentence)]) == []
    assert inspect_copy([]) == []


@pytest.mark.parametrize(
    "body",
    [
        "博主表示感谢。",
        "若资金未按预期到位，则原计划应当延后执行。",
        "对于今天的情况博主不建议大家跟随操作。",
        "报告仅供学习参考，内容不构成投资建议。",
        "博主说：“这条长期观点应该保留，不能改写。”",
        "博主在最后反复问观众，你们明白刚才的意思了吗？",
    ],
)
def test_repeated_short_remarks_and_qualifications_are_protected(body: str) -> None:
    assert inspect_copy([("风险提醒", body * 2), ("风险提醒", body * 2)]) == []


def test_large_input_is_bounded_and_never_treated_as_a_complete_tail() -> None:
    prefix = "主播谈政策窗口。"
    assert inspect_copy([("", prefix + "“" * 100_000 + "全窗" * 100_000)]) == [(0, "speaker")]
    assert inspect_copy([("", "成交" * 16_380 + "未给出数据、来源或口径，因此博主不采信。")]) == []
    assert inspect_copy([("", "，" * 30_000 + "本窗主播问好。")]) == [(0, "window"), (0, "speaker")]
