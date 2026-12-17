"""POC-07 首轮只读抽样预算。离线计算，不含凭据、请求或授权逻辑。"""

from decimal import Decimal

# 每个条目是独立的请求上限。包括失败尝试，不能跨项目挪用。
WEB_PRICE = Decimal(5) / Decimal(1000)
SEARCH = {"search": 4, "fetch": 4}
A_SHARE = {
    "hithink": {
        "snapshot": 1,
        "daily": 1,
        "index_daily": 1,
        "income": 1,
        "balance": 1,
        "cashflow": 1,
        "notice_list": 1,
        "notice_detail": 1,
    },
    "tushare": {
        "rt_k": 1,
        "daily": 1,
        "adj_factor": 1,
        "index_daily": 1,
        "income": 1,
        "balancesheet": 1,
        "cashflow": 1,
        "anns_d": 1,
        "etf_share_size": 1,
        "margin": 1,
    },
}
# 每个市场分别取一只股票，年报一次取三表，中报或季报另查一次。
MARKETS = ("700.HK", "AAPL.US")
LONGBRIDGE = {
    "quote": 1,
    "daily": 1,
    "annual": 1,
    "interim_or_quarter": 1,
    "filings": 1,
}


def estimate(source: str) -> tuple[int, Decimal]:
    """金融数据只允许已确认无新增费用的请求。未知价格不纳入可执行额度。"""
    if source not in A_SHARE:
        raise ValueError("A 股必须单选 hithink 或 tushare")
    web_calls = sum(SEARCH.values())
    calls = (
        web_calls
        + sum(A_SHARE[source].values())
        + len(MARKETS) * sum(LONGBRIDGE.values())
    )
    return calls, WEB_PRICE * web_calls


if __name__ == "__main__":
    for name in A_SHARE:
        attempts, amount = estimate(name)
        print(f"{name} 单独方案：最多 {attempts} 次请求，新增费用上限 {amount:.2f} 元")
