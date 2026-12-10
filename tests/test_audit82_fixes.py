"""Vòng rà soát 82 — khuyến mại sâu lần bốn.

CK1 tên khuyến mại vô hình/bidi/chỉ dấu tổ hợp vẫn lưu (BV1 mới chặn
    ký tự điều khiển), bảng/dropdown hiện dòng trống.
CK2 số liệu khuyến mại đời cũ rác (usage_limit/discount_value/
    bonus_days/plan_id dạng chữ, âm, vượt trần) làm list/best/tự áp
    dụng/đăng ký vỡ ValueError/IntegrityError thô, tặng ngày âm rút
    ngắn hạn, tặng 99999 ngày kéo hạn hàng trăm năm.
CK3 sửa từng phần khuyến mại bị trường cũ rác chặn (như gói CJ1):
    đổi tên thôi cũng lỗi vì discount/usage/plan cũ rác.
CK4 người bán chuyển nhượng gói xong phía giao diện vẫn coi là thành
    viên mới (state.subscriptions không còn gói của họ) nên preview
    hiện khuyến mại người mới mà server từ chối; API hội viên thiếu
    cờ đã từng đăng ký gồm cả gói đã chuyển đi.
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
        self.conn = init_db(Path(self.tmp.name) / "audit82.db")
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member82 {self.seq}",
            "phone": f"09000082{self.seq:02d}",
        })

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

    def corrupt(self, promo_id, column, value):
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute(
            f"UPDATE promotions SET {column} = ? WHERE id = ?",
            (value, promo_id))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")


class PromotionNameInvisibleTest(_Base):
    def test_create_rejects_invisible_name(self):
        for bad in ("​‌", "KM‮abc", "́́", "KM﻿"):
            with self.subTest(name=repr(bad)):
                with self.assertRaises(services.GymError):
                    self.promo(name=bad)
        self.assertEqual(services.list_promotions(self.conn), [])

    def test_update_rejects_invisible_name(self):
        promo = self.promo()
        with self.assertRaises(services.GymError):
            services.update_promotion(
                self.conn, promo["id"], {"name": "​"})
        self.assertEqual(
            services.get_promotion(self.conn, promo["id"])["name"],
            "Khai trương")


class LegacyPromotionValuesTest(_Base):
    def test_garbage_values_do_not_crash_and_do_not_apply(self):
        cases = (
            ("usage_limit", "abc"), ("usage_limit", -5),
            ("discount_value", "abc"), ("discount_value", 150),
            ("discount_value", -10), ("plan_id", "abc"),
        )
        for column, value in cases:
            with self.subTest(column=column, value=value):
                member = self.member()
                plan = self.plan(months=1 + self.seq)
                promo = self.promo(name=f"KM {column} {value}")
                self.corrupt(promo["id"], column, value)
                listed = [p for p in services.list_promotions(self.conn)
                          if p["id"] == promo["id"]]
                self.assertEqual(listed[0]["status"], "inactive")
                self.assertIsNone(
                    services.best_promotion(
                        self.conn, plan["id"], member["id"]))
                sub = services.create_subscription(self.conn, {
                    "member_id": member["id"], "plan_id": plan["id"]})
                self.assertIsNone(sub["promotion_id"])
                with self.assertRaises(services.GymError):
                    services.create_subscription(self.conn, {
                        "member_id": member["id"], "plan_id": plan["id"],
                        "promotion_id": promo["id"]})
                self.assertEqual(
                    services.dashboard(self.conn)["active_promotions"], [])

    def test_garbage_bonus_days_do_not_crash_or_extend(self):
        for value in ("abc", -7, 99999):
            with self.subTest(value=value):
                member = self.member()
                plan = self.plan(months=1 + self.seq)
                promo = self.promo(
                    name=f"Tặng {value}", benefit_type="bonus_days",
                    discount_value=0, bonus_days=7)
                self.corrupt(promo["id"], "bonus_days", value)
                self.assertEqual(
                    services.get_promotion(self.conn, promo["id"])["status"],
                    "inactive")
                sub = services.create_subscription(self.conn, {
                    "member_id": member["id"], "plan_id": plan["id"]})
                self.assertIsNone(sub["promotion_id"])
                self.assertEqual(sub["bonus_days_applied"], 0)

    def test_usage_limit_zero_stays_unlimited(self):
        member = self.member()
        plan = self.plan()
        promo = self.promo(usage_limit=5)
        self.corrupt(promo["id"], "usage_limit", 0)
        listed = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(listed["status"], "active")
        self.assertFalse(listed["usage_exhausted"])
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"]})
        self.assertEqual(sub["promotion_id"], promo["id"])


class PromotionPartialUpdateLegacyTest(_Base):
    def test_partial_update_ignores_legacy_garbage_fields(self):
        for column, value in (("usage_limit", "abc"),
                              ("discount_value", "abc"),
                              ("discount_value", 150),
                              ("plan_id", "abc")):
            with self.subTest(column=column, value=value):
                promo = self.promo(name=f"KM {column} {value}")
                self.corrupt(promo["id"], column, value)
                updated = services.update_promotion(
                    self.conn, promo["id"], {"name": "Tên mới"})
                self.assertEqual(updated["name"], "Tên mới")
                # Chưa sửa trường rác thì chương trình vẫn không chạy.
                self.assertEqual(updated["status"], "inactive")

    def test_fixing_garbage_field_reactivates(self):
        promo = self.promo(usage_limit=5)
        self.corrupt(promo["id"], "usage_limit", "abc")
        updated = services.update_promotion(
            self.conn, promo["id"], {"usage_limit": 5})
        self.assertEqual(updated["status"], "active")
        self.assertEqual(updated["usage_limit"], 5)


class TransferredSellerPreviousTest(_Base):
    def test_seller_has_previous_subscription_flag(self):
        seller = self.member()
        buyer = self.member()
        plan = self.plan()
        sub = services.create_subscription(self.conn, {
            "member_id": seller["id"], "plan_id": plan["id"],
            "promotion_id": None})
        services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": buyer["id"]})
        listed = {m["id"]: m for m in services.list_members(self.conn)}
        self.assertTrue(listed[seller["id"]]["has_previous_subscription"])
        self.assertTrue(listed[buyer["id"]]["has_previous_subscription"])
        fresh = self.member()
        listed = {m["id"]: m for m in services.list_members(self.conn)}
        self.assertFalse(listed[fresh["id"]]["has_previous_subscription"])
        self.assertTrue(
            services.get_member(self.conn, seller["id"])
            ["has_previous_subscription"])


if __name__ == "__main__":
    unittest.main()
