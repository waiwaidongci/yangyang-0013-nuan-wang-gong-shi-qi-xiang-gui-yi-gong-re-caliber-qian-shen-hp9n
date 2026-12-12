from decimal import ROUND_HALF_UP, Decimal


class MeterRuleError(ValueError):
    """表底换算或衔接规则不满足，由路由层翻译成 409。"""


def counter_delta(dial, multiplier, start, end, rollover):
    """按表盘上界与倍率把首尾表底差折算成 MWh，回零日加上一圈上界。"""
    if max(start, end) >= dial:
        raise MeterRuleError("表盘读数须严格小于清零上界")
    if rollover != (end < start):
        raise MeterRuleError("倒走读数与清零标记不一致，请核对表盘和交班记录")
    delta = (end - start + (dial if rollover else Decimal(0))) * multiplier
    if delta > 25000:
        raise MeterRuleError("倍率折算热量超出单日日账量程")
    return delta.quantize(Decimal(".001"), rounding=ROUND_HALF_UP)
