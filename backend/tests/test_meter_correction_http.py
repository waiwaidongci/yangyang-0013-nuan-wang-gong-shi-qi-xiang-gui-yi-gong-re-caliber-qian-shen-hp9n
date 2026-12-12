"""HTTP 端到端测试：用 TestClient 与假连接验证勘误接口的鉴权、载荷与幂等。

不依赖 PostgreSQL/Redis：替换 core.db 与 redis 探测，服务函数在假连接上运行。
"""
import os
import unittest
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("DATABASE_URL", "postgresql://x/x")
os.environ["SEED_DEMO"] = "false"

import core
import meter_corrections as mc
import meter_routes
from fastapi.testclient import TestClient

from tests.test_meter_corrections_service import FakeCx
import app as app_module
import domain as domain_module


class HttpCorrectionTests(unittest.TestCase):
    def setUp(self):
        self.cx = FakeCx()

        # 服务层协作函数（其它测试会 monkeypatch，这里显式安装本测试需要的内存版本）
        self._service_bindings = (mc.period_for, mc.writable_period, mc.add_entry, mc.readings)
        mc.period_for = lambda cx, period_id, lock=False: {"id": period_id, "code": "H-1123"}

        def fake_writable(cx, period_id):
            if cx.notice:
                from fastapi import HTTPException
                raise HTTPException(409, "该账期已签发公示")
            return {"id": period_id, "code": "H-1123"}

        def fake_add_entry(cx, period_id, data, email, via_meter=False):
            new_revision = cx.revisions[data["day"]] + 1
            row = {"id": cx.next_input, "revision": new_revision, **data}
            cx.next_input += 1
            cx.revisions[data["day"]] = new_revision
            cx.inputs[row["id"]] = row
            return row

        def fake_readings(cx, meter_id, day):
            return cx.neighbors.get(day)

        mc.writable_period, mc.add_entry, mc.readings = fake_writable, fake_add_entry, fake_readings

        # 先在未打补丁前捕获原始 db 绑定，避免抓到别的测试留下的假实现
        self._bindings = [(module, module.db)
                          for module in (core, app_module, domain_module, meter_routes)]

        @contextmanager
        def fake_db():
            yield self.cx

        for module, _ in self._bindings:
            module.db = fake_db

        core.CACHE.ping = lambda: True
        # 不走 lifespan（其建表 SQL 由真实 PostgreSQL 承担），只验证路由与服务编排
        self.client = TestClient(app_module.app, raise_server_exceptions=False)
        from core import token_for
        token = token_for({"email": "operator@demo.local", "role": "operator"})
        self.headers = {"Authorization": f"Bearer {token}"}
        self.payload = {
            "first_day": "2026-11-22", "second_day": "2026-11-23",
            "expected_first_revision": 1, "expected_second_revision": 1,
            "first_reading": {"before_reading": 100, "after_reading": 210, "rollover": False},
            "second_reading": {"before_reading": 210, "after_reading": 50, "rollover": True},
            "idempotency_key": "CORR-20261123-HTTP", "reason": "交班表底抄错，联合勘误",
            "source_ref": "shift-handover-1123.pdf",
        }

    def tearDown(self):
        for module, original in self._bindings:
            module.db = original
        (mc.period_for, mc.writable_period, mc.add_entry, mc.readings) = self._service_bindings

    def test_correction_endpoint_and_idempotent_retry(self):
        url = "/api/heat-periods/1/meters/7/corrections"
        first = self.client.post(url, json=self.payload, headers=self.headers)
        self.assertEqual(first.status_code, 201, first.text)
        body = first.json()
        self.assertFalse(body["idempotent"])
        self.assertEqual(body["days"][1]["mwh"], 840.0)

        second = self.client.post(url, json=self.payload, headers=self.headers)
        self.assertEqual(second.status_code, 201, second.text)
        self.assertTrue(second.json()["idempotent"])
        self.assertEqual(len(self.cx.corrections), 1)

        ledger = self.client.get("/api/heat-periods/1/meters/corrections", headers=self.headers)
        self.assertEqual(ledger.status_code, 200)
        self.assertEqual(ledger.json()["corrections"][0]["idempotency_key"], "CORR-20261123-HTTP")

    def test_stale_revision_returns_409(self):
        # 假库中昨日已到 v2，而客户端仍按 v1 提交 -> 乐观检测退回
        self.cx.revisions[date(2026, 11, 22)] = 2
        self.cx.journals[(7, date(2026, 11, 22))]["revision"] = 2
        response = self.client.post("/api/heat-periods/1/meters/7/corrections",
                                    json=self.payload, headers=self.headers)
        self.assertEqual(response.status_code, 409)
        self.assertIn("退回重核", response.json()["detail"])
        self.assertEqual(self.cx.corrections, [])

    def test_requires_authentication(self):
        response = self.client.post("/api/heat-periods/1/meters/7/corrections", json=self.payload)
        self.assertEqual(response.status_code, 401)

    def test_model_rejects_non_adjacent_days(self):
        payload = {**self.payload, "first_day": "2026-11-21"}
        response = self.client.post("/api/heat-periods/1/meters/7/corrections",
                                    json=payload, headers=self.headers)
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
