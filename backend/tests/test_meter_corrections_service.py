"""服务层编排测试：用假连接覆盖锁、乐观并发、幂等与整笔回滚。

不启动 PostgreSQL：把 meter_corrections 模块内的协作函数替换为内存实现，
仍走 submit_correction 的完整事务编排，验证业务顺序与失败路径。
"""
import unittest
from datetime import date
from decimal import Decimal

from fastapi import HTTPException

import meter_corrections as mc
from meter_correction_models import MeterCorrection

D1, D2 = date(2026, 11, 22), date(2026, 11, 23)
METER = {"id": 7, "zone_id": 3, "zone_name": "北岸住宅", "serial": "H-1123-A",
         "dial_limit": Decimal("1000"), "multiplier": Decimal("1")}


def _body(**overrides):
    data = {
        "first_day": D1, "second_day": D2,
        "expected_first_revision": 1, "expected_second_revision": 1,
        "first_reading": {"before_reading": 100, "after_reading": 210, "rollover": False},
        "second_reading": {"before_reading": 210, "after_reading": 50, "rollover": True},
        "idempotency_key": "CORR-20261123-01", "reason": "交班表底抄错，联合勘误",
        "source_ref": "shift-handover-1123.pdf",
    }
    data.update(overrides)
    return MeterCorrection(**data)


class FakeCx:
    def __init__(self, current_revisions=None, neighbors=None, notice=False):
        self.locks = []
        self.journals = {}          # (meter, day) -> 最新流水
        self.inputs = {}            # input_id -> 日账
        self.corrections = []       # 已登记勘误
        self.next_journal = 100
        self.next_input = 500
        self.revisions = current_revisions or {D1: 1, D2: 1}
        self.neighbors = neighbors or {}
        self.notice = notice
        self._seed()

    def _seed(self):
        for day, rev in self.revisions.items():
            input_id = self.next_input
            self.next_input += 1
            self.inputs[input_id] = {"id": input_id, "revision": rev}
            self.journals[(7, day)] = {
                "id": self.next_journal, "meter_id": 7, "input_id": input_id, "day": day,
                "before_reading": Decimal(100 if day == D1 else 200),
                "after_reading": Decimal(200 if day == D1 else 300),
                "rollover": False, "revision": rev,
            }
            self.next_journal += 1

    def execute(self, sql, params=None):
        if "pg_advisory_xact_lock" in sql:
            self.locks.append(params[0])
            return self
        if sql.startswith("SELECT * FROM heating_periods"):
            return _Result([{"id": 1, "code": "H-1123"}])
        if "FROM public_notices" in sql:
            return _Result([{"id": 1}] if self.notice else [])
        if "zone_meters m JOIN heated_zones" in sql:
            return _Result([METER])
        if "meter_reading_corrections" in sql and sql.strip().startswith("SELECT"):
            if len(params) == 2:  # 幂等查询：表号 + 令牌
                return _Result([row for row in self.corrections
                                if row["meter_id"] == params[0] and row["idempotency_key"] == params[1]])
            return _Result(list(self.corrections))  # 账期勘误台账
        if "meter_journal j" in sql and "FOR UPDATE OF j" in sql:
            return _Result([self.journals[(params[0], params[1])]] if (params[0], params[1]) in self.journals else [])
        if sql.strip().startswith("INSERT INTO meter_journal"):
            meter_id, input_id, day, before, after, rollover, previous = params
            row = {"id": self.next_journal, "meter_id": meter_id, "input_id": input_id, "day": day,
                   "before_reading": before, "after_reading": after, "rollover": rollover,
                   "previous_journal_id": previous}
            self.next_journal += 1
            self.journals[(meter_id, day)] = row
            return _Result([row])
        if sql.strip().startswith("INSERT INTO meter_reading_corrections"):
            p = params
            row = {"id": len(self.corrections) + 1, "status": "posted",
                   "meter_id": p["meter_id"], "first_day": p["first_day"], "second_day": p["second_day"],
                   "idempotency_key": p["idempotency_key"], "reason": p["reason"],
                   "first_new_journal_id": p["fj"], "second_new_journal_id": p["sj"],
                   "first_new_revision": p["fnr"], "second_new_revision": p["snr"],
                   "first_new_mwh": p["fmwh"], "second_new_mwh": p["smwh"], "entered_by": p["actor"]}
            self.corrections.append(row)
            return _Result([row])
        raise AssertionError(f"未模拟的 SQL: {sql[:60]}")


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class ServiceOrchestrationTests(unittest.TestCase):
    def setUp(self):
        self._saved = (mc.period_for, mc.writable_period, mc.add_entry, mc.readings)

        def fake_period(cx, period_id, lock=False):
            return {"id": period_id, "code": "H-1123"}

        def fake_writable(cx, period_id):
            if cx.notice:
                raise HTTPException(409, "该账期已签发公示")
            return fake_period(cx, period_id)

        def fake_add_entry(cx, period_id, data, email, via_meter=False):
            new_revision = cx.revisions[data["day"]] + 1
            row = {"id": cx.next_input, "revision": new_revision, **data}
            cx.next_input += 1
            cx.revisions[data["day"]] = new_revision
            cx.inputs[row["id"]] = row
            return row

        def fake_readings(cx, meter_id, day):
            return cx.neighbors.get(day)

        mc.period_for = fake_period
        mc.writable_period = fake_writable
        mc.add_entry = fake_add_entry
        mc.readings = fake_readings

    def tearDown(self):
        mc.period_for, mc.writable_period, mc.add_entry, mc.readings = self._saved

    def test_posts_both_days_together_and_takes_shared_lock(self):
        cx = FakeCx()
        receipt = mc.submit_correction(cx, 1, 7, _body(), "operator@demo.local")
        self.assertEqual(cx.locks, [mc.METER_LOCK_KEY])
        # 与 heat_book.freeze 使用同一把锁，保证冻结/勘误互斥
        import inspect
        import heat_book
        self.assertIn(str(mc.METER_LOCK_KEY), inspect.getsource(heat_book.freeze))
        self.assertFalse(receipt["idempotent"])
        self.assertEqual(len(cx.corrections), 1)
        self.assertEqual(cx.revisions[D1], 2)
        self.assertEqual(cx.revisions[D2], 2)
        self.assertEqual(receipt["days"][0]["mwh"], Decimal("110.000"))
        self.assertEqual(receipt["days"][1]["mwh"], Decimal("840.000"))

    def test_retry_same_correction_does_not_post_again(self):
        cx = FakeCx()
        first = mc.submit_correction(cx, 1, 7, _body(), "operator@demo.local")
        second = mc.submit_correction(cx, 1, 7, _body(), "operator@demo.local")
        self.assertEqual(len(cx.corrections), 1)
        self.assertEqual(second["correction"]["id"], first["correction"]["id"])
        self.assertTrue(second["idempotent"])
        # 重试不产生新流水、新版本
        self.assertEqual(cx.revisions[D1], 2)
        self.assertEqual(cx.revisions[D2], 2)

    def test_stale_revision_is_rejected_for_recheck(self):
        cx = FakeCx(current_revisions={D1: 2, D2: 1})
        with self.assertRaises(HTTPException) as ctx:
            mc.submit_correction(cx, 1, 7, _body(), "operator@demo.local")
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIn("退回重核", ctx.exception.detail)
        self.assertEqual(cx.corrections, [])
        self.assertEqual(cx.revisions[D2], 1)

    def test_rule_failure_rolls_back_both_days(self):
        cx = FakeCx()
        bad = _body(second_reading={"before_reading": 210, "after_reading": 50, "rollover": False})
        with self.assertRaises(HTTPException):
            mc.submit_correction(cx, 1, 7, bad, "operator@demo.local")
        self.assertEqual(cx.corrections, [])
        # 任一天过不了校验，两条日账都不得新增
        self.assertEqual(cx.revisions[D1], 1)
        self.assertEqual(cx.revisions[D2], 1)

    def test_neighbor_boundary_mismatch_rejected(self):
        cx = FakeCx(neighbors={date(2026, 11, 21): {"after_reading": Decimal(99)}})
        with self.assertRaises(HTTPException) as ctx:
            mc.submit_correction(cx, 1, 7, _body(), "operator@demo.local")
        self.assertIn("不衔接", ctx.exception.detail)
        self.assertEqual(cx.corrections, [])

    def test_published_period_is_frozen(self):
        cx = FakeCx(notice=True)
        with self.assertRaises(HTTPException):
            mc.submit_correction(cx, 1, 7, _body(), "operator@demo.local")
        self.assertEqual(cx.corrections, [])


if __name__ == "__main__":
    unittest.main()
