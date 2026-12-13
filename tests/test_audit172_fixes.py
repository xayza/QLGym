"""Vòng rà soát 172 — khuyến mại sâu lần mười một.

Q1 promotion_id = 0/"0"/khoảng trắng/false là cùng "không có mã" như
    null rõ ràng (legacyId phía giao diện trả 0 khi chưa chọn): đăng ký
    không áp dụng khuyến mại, không báo "không tìm thấy"/"không hợp lệ"
    như mã thật gõ sai; mã rác "abc"/-1/True vẫn báo lỗi.
Q2 usage_limit = "0"/"0.0"/toàn giác là "không giới hạn" như dữ liệu
    đời cũ (vòng 82) và như số 0 đã về None: tạo/sửa đều lưu None,
    dùng được nhiều suất; âm/"1.5"/"abc" vẫn báo lỗi.
Q3 plan_id = "0"/"0.0" trong payload khuyến mại là cùng "mọi gói" như
    số 0 đã về None: không báo "không tìm thấy gói" như mã gói thật
    gõ sai; "abc"/-1 vẫn báo lỗi.
Q4 Form đăng ký/gia hạn/đổi gói: chọn rõ "Không áp dụng" rồi đổi gói/
    hội viên thì không tự chọn lại ưu đãi tốt nhất (xem harness JS).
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
from app.services import GymError

TODAY = services.today()


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit172.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member172 {self.seq}",
            "phone": f"0900172{self.seq:03d}",
        })

    def plan(self, price=300000, months=1, sessions=None):
        data = {"price_vnd": price, "duration_months": months}
        if sessions:
            data["session_limit"] = sessions
        return services.create_plan(self.conn, data)

    def promo(self, **kw):
        payload = {
            "name": "KM172", "start_date": day(-1), "end_date": day(30),
            "benefit_type": "discount_fixed", "discount_value": 100000,
            "applies_to": "all", "usage_limit": None,
        }
        payload.update(kw)
        return services.create_promotion(self.conn, payload)

    def subscribe(self, member, plan, **kw):
        payload = {"member_id": member["id"], "plan_id": plan["id"]}
        payload.update(kw)
        return services.create_subscription(self.conn, payload)

    def missed(self, member):
        rows = services.list_subscriptions(self.conn, member["id"])
        return rows[0]["missed_promotions"] if rows else []


class PromotionIdZeroTest(_Base):
    def test_zero_variants_mean_no_promotion(self):
        plan = self.plan()
        promo = self.promo()
        for value in (0, "0", " ", "0.0", False):
            with self.subTest(value=value):
                member = self.member()
                sub = self.subscribe(member, plan, promotion_id=value)
                self.assertIsNone(sub["promotion_id"])
                self.assertEqual(sub["promotion_name"], None)
                self.assertIn(promo["name"], self.missed(member))

    def test_garbage_promotion_id_still_errors(self):
        plan = self.plan()
        for value in ("abc", -1, True, "1.5"):
            with self.subTest(value=value):
                member = self.member()
                with self.assertRaises(GymError):
                    self.subscribe(member, plan, promotion_id=value)

    def test_change_with_zero_promotion_id_means_no_apply(self):
        plan1 = self.plan(months=1, sessions=21)
        plan2 = self.plan(price=600000, months=3)
        bonus = self.promo(
            name="KM-bonus", benefit_type="bonus_days", bonus_days=7,
            applies_to="new_member", usage_limit=1)
        member = self.member()
        old = self.subscribe(member, plan1, promotion_id=bonus["id"])
        self.assertEqual(old["bonus_days_applied"], 7)
        changed = services.change_subscription(
            self.conn, old["id"],
            {"plan_id": plan2["id"], "promotion_id": 0})
        self.assertIsNone(changed["promotion_id"])
        self.assertEqual(changed["bonus_days_applied"], 0)
        self.assertIn(bonus["name"], self.missed(member))

    def test_renew_with_zero_promotion_id_means_no_apply(self):
        plan = self.plan()
        promo = self.promo()
        member = self.member()
        first = self.subscribe(member, plan, promotion_id=promo["id"])
        renewed = services.renew_subscription(
            self.conn, first["id"], {"promotion_id": "0"})
        self.assertIsNone(renewed["promotion_id"])


class UsageLimitZeroTest(_Base):
    def test_zero_string_means_unlimited_on_create(self):
        plan = self.plan()
        for value in ("0", "0.0", "０"):
            with self.subTest(value=value):
                promo = self.promo(
                    name=f"KM-u-{value}", usage_limit=value)
                self.assertIsNone(promo["usage_limit"])
                self.assertEqual(promo["status"], "active")
                first = self.subscribe(self.member(), plan)
                second = self.subscribe(self.member(), plan)
                self.assertEqual(first["promotion_id"], promo["id"])
                self.assertEqual(second["promotion_id"], promo["id"])
                listed = services.get_promotion(self.conn, promo["id"])
                self.assertFalse(listed["usage_exhausted"])

    def test_zero_string_clears_limit_on_update(self):
        promo = self.promo(name="KM-u-clear", usage_limit=5)
        updated = services.update_promotion(
            self.conn, promo["id"], {"usage_limit": "0"})
        self.assertIsNone(updated["usage_limit"])
        self.assertEqual(updated["status"], "active")

    def test_bad_usage_limit_still_errors(self):
        for value in (-1, "-5", "1.5", "abc"):
            with self.subTest(value=value):
                with self.assertRaises(GymError):
                    self.promo(name=f"KM-bad-{value}", usage_limit=value)


class PlanIdZeroTest(_Base):
    def test_zero_variants_mean_all_plans(self):
        plan = self.plan()
        for value in ("0", "0.0", "０"):
            with self.subTest(value=value):
                promo = self.promo(name=f"KM-p-{value}", plan_id=value)
                self.assertIsNone(promo["plan_id"])
                member = self.member()
                sub = self.subscribe(member, plan, promotion_id=promo["id"])
                self.assertEqual(sub["promotion_id"], promo["id"])

    def test_bad_plan_id_still_errors(self):
        for value in ("abc", -1):
            with self.subTest(value=value):
                with self.assertRaises(GymError):
                    self.promo(name=f"KM-pbad-{value}", plan_id=value)


class BestPromotionValueTest(_Base):
    def test_fixed_beats_bonus_with_lower_converted_value(self):
        plan = self.plan(price=300000, months=2, sessions=21)
        fixed = self.promo(name="KM-fixed", discount_value=100000)
        self.promo(
            name="KM-bonus", benefit_type="bonus_days", bonus_days=7,
            applies_to="new_member")
        member = self.member()
        best = services.best_promotion(self.conn, plan["id"], member["id"])
        self.assertEqual(best["id"], fixed["id"])

    def test_bonus_beats_fixed_with_higher_converted_value(self):
        plan = self.plan(price=300000, months=1, sessions=22)
        self.promo(name="KM-fixed", discount_value=100000)
        bonus = self.promo(
            name="KM-bonus", benefit_type="bonus_days", bonus_days=30,
            applies_to="new_member")
        member = self.member()
        best = services.best_promotion(self.conn, plan["id"], member["id"])
        self.assertEqual(best["id"], bonus["id"])

    def test_registration_date_window(self):
        plan = self.plan()
        window = self.promo(
            name="KM-window", start_date=day(-5), end_date=day(-1),
            discount_value=50000)
        member = self.member()
        best = services.best_promotion(
            self.conn, plan["id"], member["id"],
            registration_date=TODAY - timedelta(days=1))
        self.assertEqual(best["id"], window["id"])
        self.assertIsNone(services.best_promotion(
            self.conn, plan["id"], member["id"],
            registration_date=TODAY))


class BonusAndSnapshotGuardTest(_Base):
    def test_bonus_days_added_to_end_date(self):
        plan = self.plan(price=300000, months=1, sessions=23)
        bonus = self.promo(
            name="KM-bonus", benefit_type="bonus_days", bonus_days=7,
            applies_to="new_member")
        member = self.member()
        sub = self.subscribe(member, plan, promotion_id=bonus["id"])
        self.assertEqual(sub["bonus_days_applied"], 7)
        expected_end = services.subscription_end(TODAY, 1) + timedelta(days=7)
        self.assertEqual(sub["end_date"], expected_end.isoformat())

    def test_queued_subscription_does_not_reapply_new_member_bonus(self):
        plan = self.plan(price=300000, months=2, sessions=24)
        bonus = self.promo(
            name="KM-bonus", benefit_type="bonus_days", bonus_days=7,
            applies_to="new_member")
        member = self.member()
        first = self.subscribe(member, plan, promotion_id=bonus["id"])
        second = self.subscribe(member, plan)
        self.assertNotEqual(second["promotion_id"], bonus["id"])
        self.assertEqual(second["bonus_days_applied"], 0)
        first_end = date.fromisoformat(first["end_date"])
        self.assertEqual(
            second["start_date"], (first_end + timedelta(days=1)).isoformat())

    def test_change_reuses_own_limited_new_member_bonus(self):
        plan1 = self.plan(months=1, sessions=25)
        plan2 = self.plan(price=600000, months=3)
        bonus = self.promo(
            name="KM-bonus", benefit_type="bonus_days", bonus_days=7,
            applies_to="new_member", usage_limit=1)
        member = self.member()
        old = self.subscribe(member, plan1, promotion_id=bonus["id"])
        changed = services.change_subscription(
            self.conn, old["id"],
            {"plan_id": plan2["id"], "promotion_id": bonus["id"]})
        self.assertEqual(changed["promotion_id"], bonus["id"])
        self.assertEqual(changed["bonus_days_applied"], 7)
        expected_end = services.subscription_end(TODAY, 3) + timedelta(days=7)
        self.assertEqual(changed["end_date"], expected_end.isoformat())

    def test_fixed_discount_clamped_to_plan_price(self):
        plan = self.plan()
        promo = self.promo(name="KM-huge", discount_value=10 ** 12)
        member = self.member()
        sub = self.subscribe(member, plan, promotion_id=promo["id"])
        invoice = [item for item in services.list_invoices(self.conn)
                   if item["subscription_id"] == sub["id"]][0]
        self.assertEqual(invoice["discount_vnd"], 300000)
        self.assertEqual(invoice["debt_vnd"], 0)
        self.assertEqual(invoice["status"], "paid")

    def test_promotion_name_snapshot_survives_rename(self):
        plan = self.plan()
        promo = self.promo(name="KM-orig")
        member = self.member()
        sub = self.subscribe(member, plan, promotion_id=promo["id"])
        services.update_promotion(
            self.conn, promo["id"], {"name": "KM-renamed"})
        kept = services.get_subscription(self.conn, sub["id"])
        self.assertEqual(kept["promotion_name"], "KM-orig")
        invoice = [item for item in services.list_invoices(self.conn)
                   if item["subscription_id"] == sub["id"]][0]
        self.assertEqual(invoice["promotion_name"], "KM-orig")

    def test_deleted_promotion_keeps_snapshot_but_not_reused(self):
        plan = self.plan()
        promo = self.promo(name="KM-del", discount_value=70000)
        member = self.member()
        sub = self.subscribe(member, plan, promotion_id=promo["id"])
        services.delete_promotion(self.conn, promo["id"])
        kept = services.get_subscription(self.conn, sub["id"])
        self.assertEqual(kept["promotion_name"], "KM-del")
        self.assertFalse(any(
            item["id"] == promo["id"]
            for item in services.list_promotions(self.conn)))
        self.assertIsNone(services.best_promotion(
            self.conn, plan["id"], self.member()["id"]))


if __name__ == "__main__":
    unittest.main()
