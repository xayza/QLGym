"""Vòng 37: khuyến mại sâu.

Mọi mốc ngày tương đối với hôm nay/quá khứ, không ghi cứng giờ tương lai.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db

TODAY = date.today()


class Audit37Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(
            self.conn,
            {"full_name": f"Hội Viên {self.seq}", "phone": f"09000037{self.seq:02d}"},
        )

    def plan(self, price=300000, months=1):
        return services.create_plan(
            self.conn, {"price_vnd": price, "duration_months": months}
        )

    def promo(self, **kw):
        payload = {
            "name": kw.pop("name", "KM"),
            "start_date": (TODAY - timedelta(days=30)).isoformat(),
            "end_date": (TODAY + timedelta(days=30)).isoformat(),
            "benefit_type": "discount_percent",
            "discount_value": 10,
            "applies_to": "all",
        }
        payload.update(kw)
        return services.create_promotion(self.conn, payload)

    def subscribe(self, member, plan, promo_id="AUTO", start=None):
        payload = {
            "member_id": member["id"],
            "plan_id": plan["id"],
            "start_date": (start or TODAY).isoformat(),
        }
        if promo_id != "AUTO":
            payload["promotion_id"] = promo_id
        return services.create_subscription(self.conn, payload)

    def missed_of(self, member_id):
        return services.list_subscriptions(self.conn, member_id)[0]["missed_promotions"]


class UsageLimitSlotTest(Audit37Base):
    def test_expired_subscription_releases_usage_slot(self):
        plan = self.plan()
        promo = self.promo(name="Limit1", usage_limit=1)
        old = self.subscribe(
            self.member(), plan, promo["id"], start=TODAY - timedelta(days=70)
        )
        self.assertLess(old["end_date"], TODAY.isoformat())
        newcomer = self.member()
        best = services.best_promotion(self.conn, plan["id"], newcomer["id"])
        self.assertIsNotNone(best)
        self.assertEqual(best["id"], promo["id"])
        sub = self.subscribe(newcomer, plan, promo["id"])
        self.assertEqual(sub["promotion_id"], promo["id"])

    def test_change_plan_reusing_same_limited_promotion(self):
        plan1 = self.plan()
        plan3 = self.plan(800000, 3)
        promo = self.promo(name="LimitChange", usage_limit=1)
        sub = self.subscribe(self.member(), plan1, promo["id"])
        changed = services.change_subscription(
            self.conn, sub["id"], {"plan_id": plan3["id"], "promotion_id": promo["id"]}
        )
        self.assertEqual(changed["promotion_id"], promo["id"])

    def test_dashboard_hides_exhausted_promotion(self):
        plan = self.plan()
        promo = self.promo(name="LimitDash", usage_limit=1)
        self.subscribe(self.member(), plan, promo["id"])
        active = services.dashboard(self.conn)["active_promotions"]
        self.assertNotIn(promo["id"], [p["id"] for p in active])
        listed = {p["id"]: p for p in services.list_promotions(self.conn)}
        self.assertTrue(listed[promo["id"]]["usage_exhausted"])


class MissedPromotionsTest(Audit37Base):
    def test_missed_excludes_exhausted_and_backdated(self):
        plan = self.plan()
        limited = self.promo(name="Limit1", usage_limit=1)
        self.subscribe(self.member(), plan, limited["id"])
        # Đăng ký khi suất đã hết: không phải "có khuyến mại nhưng chưa áp dụng".
        late = self.member()
        self.subscribe(late, plan, None)
        self.assertNotIn("Limit1", self.missed_of(late["id"]))
        # Khuyến mại tạo sau ngày đăng ký (dù lùi ngày chạy) không tính là bỏ lỡ.
        early = self.member()
        self.subscribe(early, plan, None)
        backdated = self.promo(name="Backdated", discount_value=50)
        # Tạo chương trình sau lúc đăng ký (lùi ngày chạy về trước).
        self.conn.execute(
            "UPDATE promotions SET created_at = datetime(created_at, '+1 hour') WHERE id = ?",
            (backdated["id"],),
        )
        self.conn.commit()
        self.assertNotIn("Backdated", self.missed_of(early["id"]))

    def test_missed_still_lists_available_promotion(self):
        plan = self.plan()
        self.promo(name="Available")
        member = self.member()
        self.subscribe(member, plan, None)
        self.assertIn("Available", self.missed_of(member["id"]))


class RenewChangeAutoApplyTest(Audit37Base):
    def test_renew_without_promotion_key_auto_applies(self):
        plan = self.plan()
        promo = self.promo(name="Renewal20", applies_to="renewal", discount_value=20)
        sub = self.subscribe(self.member(), plan, None)
        renewed = services.renew_subscription(self.conn, sub["id"], {})
        self.assertEqual(renewed["promotion_id"], promo["id"])

    def test_change_without_promotion_key_auto_applies(self):
        plan1 = self.plan()
        plan3 = self.plan(800000, 3)
        promo = self.promo(name="Renewal20", applies_to="renewal", discount_value=20)
        sub = self.subscribe(self.member(), plan1, None)
        changed = services.change_subscription(
            self.conn, sub["id"], {"plan_id": plan3["id"]}
        )
        self.assertEqual(changed["promotion_id"], promo["id"])

    def test_explicit_none_still_means_no_promotion(self):
        plan = self.plan()
        self.promo(name="Renewal20", applies_to="renewal", discount_value=20)
        sub = self.subscribe(self.member(), plan, None)
        renewed = services.renew_subscription(
            self.conn, sub["id"], {"promotion_id": None}
        )
        self.assertIsNone(renewed["promotion_id"])


class PromotionSnapshotTest(Audit37Base):
    def test_edit_after_applied_keeps_profile_and_invoice_name(self):
        plan = self.plan()
        promo = self.promo(
            name="Bonus7",
            benefit_type="bonus_days",
            bonus_days=7,
            discount_value=0,
        )
        member = self.member()
        sub = self.subscribe(member, plan, promo["id"])
        services.update_promotion(
            self.conn,
            promo["id"],
            {
                "name": "Renamed50",
                "benefit_type": "discount_percent",
                "discount_value": 50,
            },
        )
        after = services.get_subscription(self.conn, sub["id"])
        self.assertEqual(after["promotion_name"], "Bonus7")
        self.assertEqual(after["bonus_days_applied"], 7)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["promotion_name"], "Bonus7")

    def test_legacy_db_without_snapshot_column_backfills(self):
        plan = self.plan()
        promo = self.promo(name="LegacyKM")
        member = self.member()
        sub = self.subscribe(member, plan, promo["id"])
        self.conn.execute(
            "ALTER TABLE subscriptions DROP COLUMN promotion_name_snapshot"
        )
        self.conn.execute("ALTER TABLE invoices DROP COLUMN promotion_name_snapshot")
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)
        after = services.get_subscription(self.conn, sub["id"])
        self.assertEqual(after["promotion_name"], "LegacyKM")
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["promotion_name"], "LegacyKM")


if __name__ == "__main__":
    unittest.main()
