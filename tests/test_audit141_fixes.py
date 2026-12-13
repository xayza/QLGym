"""Vòng rà soát 141 — gói tập/đăng ký vòng đời sâu lần tám.

Khóa payload camelCase/biến thể bị bỏ qua lặng lẽ (sửa gói không đổi
gì vẫn báo thành công, gia hạn nhầm gói cũ, promotionId=null vẫn tự
áp dụng khuyến mại); version gói/khuyến mại âm/rác reset về 0/1;
is_active dạng số 2 bị từ chối; ngày bắt đầu dạng Việt/tên tháng bị
từ chối; tên/mô tả gói cũ vượt trần gửi lại nguyên văn bị chặn.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = date.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit141.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member141 {self.seq}",
            "phone": f"090000141{self.seq}",
        })

    def plan(self, months=1, price=300000, **extra):
        payload = {"duration_months": months, "price_vnd": price}
        payload.update(extra)
        return services.create_plan(self.conn, payload)

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)


class PayloadKeyVariantTest(_Base):
    def test_plan_create_update_camel_keys(self):
        plan = services.create_plan(self.conn, {
            "durationMonths": 1, "priceVnd": 300000,
            "sessionLimit": 10, "isActive": True,
        })
        self.assertEqual(plan["duration_months"], 1)
        self.assertEqual(plan["price_vnd"], 300000)
        self.assertEqual(plan["session_limit"], 10)
        updated = services.update_plan(self.conn, plan["id"], {
            "priceVnd": 350000, "expectedVersion": plan["version"],
        })
        self.assertEqual(updated["price_vnd"], 350000)
        # expectedVersion biến thể vẫn là khóa lạc quan thật.
        with self.assertRaises(services.GymError):
            services.update_plan(self.conn, plan["id"], {
                "priceVnd": 360000, "expectedVersion": plan["version"],
            })

    def test_subscription_lifecycle_camel_keys(self):
        member = self.member()
        other = self.member()
        plan = self.plan(1, 300000)
        plan2 = self.plan(3, 800000)
        promo = services.create_promotion(self.conn, {
            "name": "Sale141", "start_date": "2000-01-01",
            "end_date": "2999-01-01", "benefit_type": "discount_percent",
            "discount_value": 50, "applies_to": "all",
        })
        # promotionId=null tường minh: không tự áp dụng khuyến mại.
        sub = services.create_subscription(self.conn, {
            "memberId": member["id"], "planId": plan["id"],
            "promotionId": None,
        })
        self.assertIsNone(sub["promotion_id"])
        # Gia hạn chọn gói khác qua planId không được lặng lẽ gia hạn gói cũ.
        renewed = services.renew_subscription(
            self.conn, sub["id"], {"planId": plan2["id"], "promotionId": None})
        self.assertEqual(renewed["plan_id"], plan2["id"])
        self.assertIsNone(renewed["promotion_id"])
        # Đổi gói qua planId.
        changed = services.change_subscription(
            self.conn, renewed["id"], {"planId": plan["id"], "promotionId": None})
        self.assertEqual(changed["plan_id"], plan["id"])
        # Bảo lưu/chuyển nhượng qua khóa biến thể.
        frozen = services.freeze_subscription(
            self.conn, sub["id"], {"freezeDays": 3, "reason": "x"})
        self.assertEqual(
            frozen["frozen_until"], (TODAY + timedelta(days=2)).isoformat())
        services.resume_subscription(self.conn, sub["id"])
        moved = services.transfer_subscription(
            self.conn, sub["id"], {"toMemberId": other["id"]})
        self.assertEqual(moved["member_id"], other["id"])
        self.assertIsNotNone(promo)

    def test_internal_credit_alias_not_honored(self):
        member = self.member()
        plan = self.plan(1, 300000)
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None, "extraDiscountVnd": 300000,
        })
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["subscription_id"], sub["id"])
        self.assertEqual(invoice["discount_vnd"], 0)
        self.assertEqual(invoice["debt_vnd"], 300000)


class PlanPromotionVersionTest(_Base):
    def test_garbage_version_runtime_and_migration(self):
        plan = self.plan(1, 300000)
        promo = services.create_promotion(self.conn, {
            "name": "Sale141b", "start_date": "2000-01-01",
            "end_date": "2999-01-01", "benefit_type": "discount_percent",
            "discount_value": 10, "applies_to": "all",
        })
        self.conn.execute(
            "UPDATE plans SET version = 'garbage' WHERE id = ?", (plan["id"],))
        self.conn.execute(
            "UPDATE promotions SET version = -5 WHERE id = ?", (promo["id"],))
        self.conn.commit()
        updated_plan = services.update_plan(
            self.conn, plan["id"], {"price_vnd": 310000})
        self.assertGreater(updated_plan["version"], 1 << 40)
        updated_promo = services.update_promotion(
            self.conn, promo["id"], {"name": "Sale141c"})
        self.assertGreater(updated_promo["version"], 1 << 40)
        # Form cũ expected_version=1 không lọt khóa lạc quan nữa.
        with self.assertRaises(services.GymError):
            services.update_plan(self.conn, plan["id"], {
                "price_vnd": 320000, "expected_version": 1})
        # Migration mở lại DB cũng không reset version rác về 0.
        self.conn.execute(
            "UPDATE plans SET version = 'garbage' WHERE id = ?", (plan["id"],))
        self.conn.execute(
            "UPDATE promotions SET version = CAST('1.000' AS BLOB)"
            " WHERE id = ?",
            (promo["id"],))
        self.conn.commit()
        self.reopen()
        self.assertGreater(
            services.get_plan(self.conn, plan["id"])["version"], 1 << 40)
        self.assertEqual(
            services.get_promotion(self.conn, promo["id"])["version"], 1000)


class PlanActiveNumericTest(_Base):
    def test_is_active_numeric_variants(self):
        for index, value in enumerate((2, "2", "２", "2.0")):
            plan = self.plan(index + 1, 100000, is_active=value)
            self.assertEqual(plan["is_active"], 1, repr(value))
        plan = self.plan(9, 100000, is_active="0.5")
        self.assertEqual(plan["is_active"], 0)
        updated = services.update_plan(
            self.conn, plan["id"], {"is_active": 2})
        self.assertEqual(updated["is_active"], 1)


class SubscriptionStartDateTest(_Base):
    def test_vietnamese_and_month_name_start_dates(self):
        member = self.member()
        plan = self.plan(1, 300000)
        start = TODAY - timedelta(days=1)
        for raw in (
                start.strftime("%d/%m/%Y"),
                start.strftime("%d %b %Y"),
                start.isoformat() + " 10:00:00"):
            other = self.member()
            sub = services.create_subscription(self.conn, {
                "member_id": other["id"], "plan_id": plan["id"],
                "promotion_id": None, "start_date": raw,
            })
            self.assertEqual(sub["start_date"], start.isoformat(), raw)
        with self.assertRaises(services.GymError):
            services.create_subscription(self.conn, {
                "member_id": member["id"], "plan_id": plan["id"],
                "promotion_id": None,
                "start_date": start.strftime("%d/%m/%Y") + " 25:99:99",
            })

    def test_legacy_month_name_dates_normalized_and_freezable(self):
        member = self.member()
        plan = self.plan(1, 300000)
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
        })
        start = TODAY - timedelta(days=1)
        end = TODAY + timedelta(days=20)
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?"
            " WHERE id = ?",
            (start.strftime("%d %b %Y"), end.strftime("%d %b %Y"),
             sub["id"]))
        self.conn.commit()
        current = services.get_subscription(self.conn, sub["id"])
        self.assertEqual(current["start_date"], start.isoformat())
        self.assertEqual(current["end_date"], end.isoformat())
        frozen = services.freeze_subscription(
            self.conn, sub["id"], {"days": 3})
        self.assertEqual(
            frozen["frozen_until"], (TODAY + timedelta(days=2)).isoformat())


class PlanLegacyTextTest(_Base):
    def test_overlong_legacy_name_description_resend_allowed(self):
        plan = self.plan(1, 300000)
        self.conn.execute(
            "UPDATE plans SET name = ?, description = ? WHERE id = ?",
            ("ﬁ" * 60, "ﬁ" * 600, plan["id"]))
        self.conn.commit()
        current = services.get_plan(self.conn, plan["id"])
        self.assertGreater(len(current["name"]), 100)
        self.assertGreater(len(current["description"]), 1000)
        result = services.update_plan(self.conn, plan["id"], {
            "name": current["name"],
            "description": current["description"],
            "price_vnd": 310000,
        })
        self.assertEqual(result["price_vnd"], 310000)
        with self.assertRaises(services.GymError):
            services.update_plan(self.conn, plan["id"], {
                "name": current["name"] + "x"})
        with self.assertRaises(services.GymError):
            services.update_plan(self.conn, plan["id"], {
                "description": current["description"] + "x"})


if __name__ == "__main__":
    unittest.main()
