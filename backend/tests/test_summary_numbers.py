from finintel.timeline.summary_view import numbers


def test_index_names_do_not_require_numeric_evidence() -> None:
    assert numbers("沪深300ETF放量，中证1000下跌2%") == {"2%"}
    assert numbers("成交金额300元") == {"300元"}
