"""纯规则单元测试：不依赖数据库与 Web 框架，直接 python -m unittest 即可。"""
import unittest
from datetime import date, timedelta
from decimal import Decimal

from meter_correction_rules import validate_correction
from meter_units import MeterRuleError, counter_delta

D1, D2 = date(2026, 11, 22), date(2026, 11, 23)
METER = {"dial_limit": Decimal("1000"), "multiplier": Decimal("1")}
OLD1 = {"day": D1, "before": Decimal(100), "after": Decimal(200), "rollover": False, "revision": 1}
OLD2 = {"day": D2, "before": Decimal(200), "after": Decimal(300), "rollover": False, "revision": 1}


class CounterDeltaTests(unittest.TestCase):
    def test_plain_delta(self):
        self.assertEqual(counter_delta(Decimal("1000"), Decimal("1"), Decimal(100), Decimal(250), False),
                         Decimal("150.000"))

    def test_rollover_adds_dial(self):
        self.assertEqual(counter_delta(Decimal("1000"), Decimal("1"), Decimal(900), Decimal(50), True),
                         Decimal("150.000"))

    def test_rollover_flag_must_match_direction(self):
        with self.assertRaises(MeterRuleError):
            counter_delta(Decimal("1000"), Decimal("1"), Decimal(900), Decimal(50), False)
        with self.assertRaises(MeterRuleError):
            counter_delta(Decimal("1000"), Decimal("1"), Decimal(100), Decimal(200), True)

    def test_reading_must_stay_below_dial(self):
        with self.assertRaises(MeterRuleError):
            counter_delta(Decimal("1000"), Decimal("1"), Decimal(100), Decimal(1000), False)

    def test_range_and_quantize(self):
        with self.assertRaises(MeterRuleError):
            counter_delta(Decimal("100000"), Decimal("1000"), Decimal(0), Decimal(50), False)
        self.assertEqual(counter_delta(Decimal("1000"), Decimal("0.001"), Decimal(100), Decimal(250), False),
                         Decimal("0.150"))


class CorrectionRulesTests(unittest.TestCase):
    def _draft(self, first, second, meter=METER):
        return validate_correction(meter, D1, D2, OLD1, OLD2, first, second)

    def test_two_days_recalculated_with_own_rollover(self):
        draft = self._draft(
            {"before": Decimal(100), "after": Decimal(210), "rollover": False},
            {"before": Decimal(210), "after": Decimal(50), "rollover": True},
        )
        # 昨日未回零：210-100
        self.assertEqual(draft.first.mwh, Decimal("110.000"))
        # 今日回零：50-210+1000，回零圈差只作用于今日
        self.assertEqual(draft.second.mwh, Decimal("840.000"))
        self.assertEqual(draft.first.after, draft.second.before)

    def test_handover_mismatch_rejected(self):
        with self.assertRaises(MeterRuleError):
            self._draft(
                {"before": Decimal(100), "after": Decimal(211), "rollover": False},
                {"before": Decimal(210), "after": Decimal(300), "rollover": False},
            )

    def test_any_day_bad_rollover_rejects_whole_correction(self):
        with self.assertRaises(MeterRuleError):
            self._draft(
                {"before": Decimal(100), "after": Decimal(210), "rollover": False},
                {"before": Decimal(210), "after": Decimal(50), "rollover": False},
            )

    def test_days_must_be_adjacent(self):
        with self.assertRaises(MeterRuleError):
            validate_correction(
                METER, D1, D1 + timedelta(days=2), OLD1,
                {"day": D1 + timedelta(days=2), "before": Decimal(0), "after": Decimal(1),
                 "rollover": False, "revision": 1},
                {"before": Decimal(0), "after": Decimal(1), "rollover": False},
                {"before": Decimal(1), "after": Decimal(2), "rollover": False},
            )


if __name__ == "__main__":
    unittest.main()
