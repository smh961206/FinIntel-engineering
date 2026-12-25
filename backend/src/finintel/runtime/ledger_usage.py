"""费用查询共用的逐行用量；缓存分类已包含在输入中。"""

from decimal import Decimal

from sqlalchemy import BigInteger, ColumnElement, Numeric, case, cast, func

from finintel.db.models import UsageLedger

_usage = UsageLedger.usage


def ledger_tokens() -> ColumnElement[int]:
    def count(key: str) -> ColumnElement[int]:
        value = _usage[key].astext
        return case((value.regexp_match("^[0-9]{1,15}$"), cast(value, BigInteger)))

    inputs = count("input_tokens")
    outputs = count("output_tokens")
    # ASR 回执包含默认的零 Token，对账调整可能没有任何用量。
    return case(
        (
            inputs.is_not(None) | outputs.is_not(None),
            func.coalesce(inputs, 0) + func.coalesce(outputs, 0),
        )
    )


def ledger_audio_seconds() -> ColumnElement[Decimal]:
    value = _usage["audio_seconds"].astext
    return case((value.regexp_match(r"^[0-9]+(\.[0-9]+)?$"), cast(value, Numeric)))
