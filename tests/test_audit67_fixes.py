"""Vòng rà soát 67 — khuyến mại sâu lần ba.

BV1 tên khuyến mại nhận ký tự điều khiển (xuống dòng/NUL) lưu nguyên,
    vào nhật ký/hồ sơ/CSV một dòng và chèn dòng audit giả.
BV2 khuyến mại gắn gói đã xóa: sửa từng phần (không gửi plan_id) bị
    từ chối "Không tìm thấy gói tập" dù không đổi gói áp dụng; phía
    giao diện form sửa không có option gói đã xóa nên lưu là lặng lẽ
    mở rộng thành áp dụng mọi gói.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = services.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit67.db")
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def plan(self, months=1, price=300000):
        return services.create_plan(
            self.conn, {"price_vnd": price, "duration_months": months})

    def promo(self, **kw):
        data = {
            "name": "Khai trương",
            "start_date": (TODAY - timedelta(days=1)).isoformat(),
            "end_date": (TODAY + timedelta(days=30)).isoformat(),
            "benefit_type": "discount_percent",
            "discount_value": 10,
            "applies_to": "all",
        }
        data.update(kw)
        return services.create_promotion(self.conn, data)


class PromotionNameControlTest(_Base):
    def test_create_rejects_control_chars_in_name(self):
        for bad in ("Bad\nName", "Bad\x00Name", "Bad\tName", "Bad\x7fName"):
            with self.assertRaises(services.GymError, msg=repr(bad)):
                self.promo(name=bad)
        self.assertEqual(services.list_promotions(self.conn), [])

    def test_update_rejects_control_chars_in_name(self):
        promo = self.promo()
        with self.assertRaises(services.GymError):
            services.update_promotion(
                self.conn, promo["id"], {"name": "Mới\nDòng giả"})
        self.assertEqual(
            services.get_promotion(self.conn, promo["id"])["name"],
            "Khai trương")


class PromotionDeletedPlanTest(_Base):
    def test_partial_update_keeps_deleted_plan(self):
        plan = self.plan(months=3, price=800000)
        promo = self.promo(plan_id=plan["id"])
        services.delete_plan(self.conn, plan["id"])
        updated = services.update_promotion(
            self.conn, promo["id"], {"name": "Khai trương 2"})
        self.assertEqual(updated["name"], "Khai trương 2")
        self.assertEqual(updated["plan_id"], plan["id"])

    def test_switching_to_deleted_or_missing_plan_still_rejected(self):
        plan = self.plan(months=3, price=800000)
        other = self.plan(months=6, price=1500000)
        promo = self.promo(plan_id=other["id"])
        services.delete_plan(self.conn, plan["id"])
        with self.assertRaises(services.GymError):
            services.update_promotion(
                self.conn, promo["id"], {"plan_id": plan["id"]})
        with self.assertRaises(services.GymError):
            self.promo(name="Mới", plan_id=plan["id"])
        with self.assertRaises(services.GymError):
            self.promo(name="Mới 2", plan_id=999999)

    def test_deleted_plan_name_marked_in_promotion_list(self):
        plan = self.plan(months=3, price=800000)
        promo = self.promo(plan_id=plan["id"])
        services.delete_plan(self.conn, plan["id"])
        listed = services.get_promotion(self.conn, promo["id"])
        self.assertIn("đã xóa", listed["plan_name"])


if __name__ == "__main__":
    unittest.main()
