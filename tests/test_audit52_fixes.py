"""Vòng 52: khuyến mại sâu lần hai.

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


class Audit52Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        self.admin_id = self.conn.execute(
            "SELECT id FROM users WHERE username = 'admin'"
        ).fetchone()["id"]

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(
            self.conn,
            {"full_name": f"Hội Viên {self.seq}", "phone": f"09000052{self.seq:02d}"},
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

    def subscribe(self, member, plan, promo_id="AUTO"):
        payload = {
            "member_id": member["id"],
            "plan_id": plan["id"],
            "start_date": TODAY.isoformat(),
        }
        if promo_id != "AUTO":
            payload["promotion_id"] = promo_id
        return services.create_subscription(self.conn, payload)

    def missed_of(self, member_id):
        return services.list_subscriptions(self.conn, member_id)[0]["missed_promotions"]


class RoundingTest(Audit52Base):
    def test_percent_discount_rounds_half_up_like_preview(self):
        # Preview JS Math.round(250 * 1%) = 3; server round() banker's = 2
        # làm hóa đơn lệch 1đ so với số tiền lễ tân đã báo khách.
        plan = self.plan(price=250)
        promo = self.promo(name="MotPhanTram", discount_value=1)
        member = self.member()
        self.subscribe(member, plan, promo["id"])
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["discount_vnd"], 3)
        self.assertEqual(
            services.promotion_value_for_plan(promo, plan), 3
        )


class MissedSnapshotTest(Audit52Base):
    def test_missed_survives_promotion_edit_and_delete(self):
        plan = self.plan()
        other = self.plan(800000, 3)
        promo = self.promo(name="Available")
        member = self.member()
        self.subscribe(member, plan, None)
        self.assertIn("Available", self.missed_of(member["id"]))
        # Sửa chương trình sang gói khác sau đăng ký: hồ sơ vẫn phải nói
        # ngày đăng ký có khuyến mại mà chưa áp dụng.
        services.update_promotion(self.conn, promo["id"], {"plan_id": other["id"]})
        self.assertIn("Available", self.missed_of(member["id"]))
        services.delete_promotion(self.conn, promo["id"])
        self.assertIn("Available", self.missed_of(member["id"]))

    def test_missed_not_invented_by_later_edit(self):
        plan = self.plan()
        other = self.plan(800000, 3)
        promo = self.promo(name="OtherPlanOnly", plan_id=other["id"])
        member = self.member()
        self.subscribe(member, plan, None)
        self.assertNotIn("OtherPlanOnly", self.missed_of(member["id"]))
        # Sau đăng ký mới sửa chương trình sang đúng gói này: lúc đăng ký
        # hội viên không áp dụng được, không phải bỏ lỡ.
        services.update_promotion(self.conn, promo["id"], {"plan_id": plan["id"]})
        self.assertNotIn("OtherPlanOnly", self.missed_of(member["id"]))

    def test_legacy_db_without_missed_snapshot_column(self):
        plan = self.plan()
        self.promo(name="LegacyMissed")
        member = self.member()
        self.subscribe(member, plan, None)
        self.conn.execute(
            "ALTER TABLE subscriptions DROP COLUMN missed_promotions_snapshot"
        )
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)
        self.assertIn("LegacyMissed", self.missed_of(member["id"]))


class PromotionCrudAuditTest(Audit52Base):
    def test_bool_and_huge_id_do_not_touch_first_promotion(self):
        promo = self.promo(name="First")
        for bad in (True, 10**30):
            with self.subTest(bad=bad):
                with self.assertRaises(services.GymError):
                    services.get_promotion(self.conn, bad)
                with self.assertRaises(services.GymError):
                    services.update_promotion(
                        self.conn, bad, {"name": "Hacked"}
                    )
                with self.assertRaises(services.GymError):
                    services.delete_promotion(self.conn, bad)
        after = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(after["name"], "First")

    def test_crud_writes_audit_with_actor(self):
        promo = services.create_promotion(
            self.conn,
            {
                "name": "Audited",
                "start_date": TODAY.isoformat(),
                "end_date": (TODAY + timedelta(days=7)).isoformat(),
                "benefit_type": "discount_percent",
                "discount_value": 10,
                "applies_to": "all",
            },
            user_id=self.admin_id,
        )
        services.update_promotion(
            self.conn, promo["id"], {"discount_value": 20}, user_id=self.admin_id
        )
        services.delete_promotion(self.conn, promo["id"], user_id=self.admin_id)
        rows = self.conn.execute(
            "SELECT action, user_id FROM audit_logs "
            "WHERE action LIKE '%_promotion' ORDER BY id"
        ).fetchall()
        self.assertEqual(
            [r["action"] for r in rows],
            ["create_promotion", "update_promotion", "delete_promotion"],
        )
        self.assertTrue(all(r["user_id"] == self.admin_id for r in rows))


class ChangeReuseNewMemberPromoTest(Audit52Base):
    def test_change_plan_reusing_new_member_bonus_promo(self):
        plan1 = self.plan()
        plan3 = self.plan(800000, 3)
        promo = self.promo(
            name="BonusNew",
            benefit_type="bonus_days",
            bonus_days=7,
            discount_value=0,
            applies_to="new_member",
            usage_limit=1,
        )
        sub = self.subscribe(self.member(), plan1, promo["id"])
        changed = services.change_subscription(
            self.conn, sub["id"], {"plan_id": plan3["id"], "promotion_id": promo["id"]}
        )
        self.assertEqual(changed["promotion_id"], promo["id"])
        self.assertEqual(changed["bonus_days_applied"], 7)


if __name__ == "__main__":
    unittest.main()
