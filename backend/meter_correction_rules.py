"""累计表底勘误的纯业务规则：衔接校验与两日各自回零重算。

本模块不接触数据库和 HTTP，便于在没有 PostgreSQL 的环境中做单元测试。
所有数值以 decimal.Decimal 传入，避免浮点误差。
"""
from dataclasses import dataclass, field
from decimal import Decimal

from meter_units import MeterRuleError, counter_delta


@dataclass
class CorrectedDay:
    """一天勘误后的表底、重算热量与所用回零标记。"""

    day: object
    before: Decimal
    after: Decimal
    rollover: bool
    mwh: Decimal


@dataclass
class CorrectionDraft:
    first_day: object
    second_day: object
    first: CorrectedDay
    second: CorrectedDay
    checks: list = field(default_factory=list)


def _same_day(left, right):
    if left != right:
        raise MeterRuleError("勘误只处理相邻两个自然日：昨日尾数与今日首数")


def validate_correction(meter, first_day, second_day, first_old, second_old,
                        corrected_first, corrected_second):
    """校验一次两日联合勘误，返回重算后的两天结果。

    meter: 含 dial_limit / multiplier 的计量表字典。
    first_old / second_old: 勘误前两日的 Reading。
    corrected_*: 含 before/after/rollover 的勘误表底字典。
    任一天不满足规则即抛 MeterRuleError，调用方必须整笔放弃、不得入账。
    """
    _same_day(second_old["day"], second_day)
    _same_day(first_old["day"], first_day)
    if (second_day - first_day).days != 1:
        raise MeterRuleError("勘误只处理相邻两个自然日：昨日尾数与今日首数")

    first_before = Decimal(corrected_first["before"])
    first_after = Decimal(corrected_first["after"])
    second_before = Decimal(corrected_second["before"])
    second_after = Decimal(corrected_second["after"])

    # 交班表底抄错的核心：昨日尾数必须等于今日首数
    if first_after != second_before:
        raise MeterRuleError("更正后昨日尾数与今日首数仍不衔接，退回重核")

    dial, multiplier = Decimal(meter["dial_limit"]), Decimal(meter["multiplier"])
    first_rollover = bool(corrected_first["rollover"])
    second_rollover = bool(corrected_second["rollover"])

    # 两天按各自回零情况分别重算热量，互不借用对方的圈差
    first_mwh = counter_delta(dial, multiplier, first_before, first_after, first_rollover)
    second_mwh = counter_delta(dial, multiplier, second_before, second_after, second_rollover)

    return CorrectionDraft(
        first_day=first_day,
        second_day=second_day,
        first=CorrectedDay(first_day, first_before, first_after, first_rollover, first_mwh),
        second=CorrectedDay(second_day, second_before, second_after, second_rollover, second_mwh),
        checks=[
            f"{first_day} 按{'回零' if first_rollover else '未回零'}重算 {first_mwh} MWh",
            f"{second_day} 按{'回零' if second_rollover else '未回零'}重算 {second_mwh} MWh",
        ],
    )
