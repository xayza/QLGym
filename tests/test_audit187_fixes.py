"""Vòng rà soát 187 — khuyến mại sâu lần mười hai (54/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- D1 Khuyến mại đời cũ có plan_id = 0/"0" trong DB bị coi không chạy
  (inactive) dù 0 là "mọi gói" như payload vòng 172 (Q3): enrich tính
  values_valid từ plan_id thô nên 0 <= 0 thành không hợp lệ, giao diện
  hiện "(gói không hợp lệ)" (plan_usable False), đăng ký báo "Khuyến
  mại không còn hiệu lực"; sửa từng phần (chỉ sửa tên) còn tắt chương
  trình oan vì guard update_promotion hạ plan_id 0 về NULL kèm
  is_active = 0. Nay 0 ("0"/"0.0"/toàn giác, số hay chuỗi) là mọi gói:
  values_valid chấp nhận, plan_usable True, sửa từng phần chỉ hạ về
  NULL mà không tắt; plan_id rác ("abc")/âm vẫn inactive/tắt như cũ.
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


def month_name(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).strftime("%d %b %Y")


def vietnamese_date(offset: int) -> str:
    d = TODAY + timedelta(days=offset)
    return f"{d.day} tháng {d.month} năm {d.year}"


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit187.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member187 {self.seq}",
            "phone": f"0900187{self.seq:03d}",
        })

    def plan(self, price=300000, months=1, sessions=None):
        data = {"price_vnd": price, "duration_months": months}
        if sessions:
            data["session_limit"] = sessions
        return services.create_plan(self.conn, data)

    def promo(self, **kw):
        payload = {
            "name": "KM187", "start_date": day(-1), "end_date": day(30),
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

    def raw_promo(self, **cols):
        base = {"name": "KM-raw", "start_date": day(-1), "end_date": day(30),
                "benefit_type": "discount_fixed", "discount_value": 100000,
                "bonus_days": 0, "applies_to": "all", "usage_limit": None,
                "is_active": 1, "deleted_at": None, "version": 0}
        base.update(cols)
        self.conn.execute("PRAGMA foreign_keys=OFF")
        cur = self.conn.execute(
            "INSERT INTO promotions(name,start_date,end_date,plan_id,benefit_type,"
            "discount_value,bonus_days,applies_to,usage_limit,is_active,deleted_at,version)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (base["name"], base["start_date"], base["end_date"], base.get("plan_id"),
             base["benefit_type"], base.get("discount_value"), base.get("bonus_days"),
             base["applies_to"], base["usage_limit"], base["is_active"],
             base["deleted_at"], base["version"]))
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.commit()
        return services.get_promotion(self.conn, int(cur.lastrowid))


class PlanIdZeroLegacyTest(_Base):
    def test_plan_id_zero_string_is_all_plans(self):
        promo = self.raw_promo(name="KM-plan0", plan_id="0")
        self.assertIsNone(promo["plan_id"])
        self.assertEqual(promo["status"], "active")
        self.assertTrue(promo["plan_usable"])
        self.assertIsNone(promo["plan_name"])

    def test_plan_id_zero_int_is_all_plans(self):
        promo = self.raw_promo(name="KM-plan0b", plan_id=0)
        self.assertIsNone(promo["plan_id"])
        self.assertEqual(promo["status"], "active")
        self.assertTrue(promo["plan_usable"])

    def test_plan_id_zero_variants_are_all_plans(self):
        for value in ("0.0", "０"):
            with self.subTest(value=value):
                promo = self.raw_promo(plan_id=value)
                self.assertIsNone(promo["plan_id"])
                self.assertEqual(promo["status"], "active")

    def test_plan_id_zero_applies_to_any_plan(self):
        promo = self.raw_promo(name="KM-plan0", plan_id="0")
        cheap = self.plan(price=10, months=2)
        member = self.member()
        sub = self.subscribe(member, cheap, promotion_id=promo["id"])
        self.assertEqual(sub["promotion_id"], promo["id"])

    def test_partial_update_keeps_zero_plan_promo_active(self):
        promo = self.raw_promo(name="KM-plan0", plan_id="0")
        updated = services.update_promotion(
            self.conn, promo["id"], {"name": "KM-plan0-doi-ten"})
        self.assertEqual(updated["is_active"], 1)
        self.assertIsNone(updated["plan_id"])
        self.assertEqual(updated["status"], "active")

    def test_plan_id_garbage_and_negative_still_invalid(self):
        for value in ("abc", -1):
            with self.subTest(value=value):
                promo = self.raw_promo(plan_id=value)
                self.assertEqual(promo["status"], "inactive")
                self.assertFalse(promo["plan_usable"])


class UsageCountVariantDateTest(_Base):
    def test_variant_dates_still_hold_slot(self):
        plan = self.plan()
        promo = self.promo(name="KM-gioihan1", usage_limit=1)
        first = self.member()
        sub = self.subscribe(first, plan, promotion_id=promo["id"])
        self.assertEqual(sub["promotion_id"], promo["id"])
        self.conn.execute(
            "UPDATE subscriptions SET start_date=?, end_date=? WHERE id=?",
            (month_name(-2), month_name(60), sub["id"]))
        self.conn.commit()
        second = self.member()
        with self.assertRaises(GymError):
            self.subscribe(second, plan, promotion_id=promo["id"])
        self.assertIsNone(
            services.best_promotion(self.conn, plan["id"], second["id"]))

    def test_garbage_end_date_frees_slot(self):
        plan = self.plan()
        promo = self.promo(name="KM-gioihan1", usage_limit=1)
        first = self.member()
        sub = self.subscribe(first, plan, promotion_id=promo["id"])
        self.conn.execute(
            "UPDATE subscriptions SET end_date='32/12/2026' WHERE id=?",
            (sub["id"],))
        self.conn.commit()
        second = self.member()
        again = self.subscribe(second, plan, promotion_id=promo["id"])
        self.assertEqual(again["promotion_id"], promo["id"])

    def test_expired_variant_end_date_frees_slot(self):
        plan = self.plan()
        promo = self.promo(name="KM-gioihan1", usage_limit=1)
        first = self.member()
        sub = self.subscribe(first, plan, promotion_id=promo["id"])
        self.conn.execute(
            "UPDATE subscriptions SET start_date=?, end_date=? WHERE id=?",
            (month_name(-32), month_name(-1), sub["id"]))
        self.conn.commit()
        second = self.member()
        again = self.subscribe(second, plan, promotion_id=promo["id"])
        self.assertEqual(again["promotion_id"], promo["id"])


class ZeroValueBestTest(_Base):
    def test_first_applicable_wins_when_value_rounds_to_zero(self):
        cheap = self.plan(price=10, months=2)
        bonus = self.promo(name="KM-bonus0", benefit_type="bonus_days",
                           bonus_days=1, applies_to="all")
        pct = self.promo(name="KM-giam0", benefit_type="discount_percent",
                         discount_value=1, applies_to="all")
        member = self.member()
        best = services.best_promotion(self.conn, cheap["id"], member["id"])
        self.assertIsNotNone(best)
        # Ca hai gia tri quy doi deu lam tron ve 0: chuong trinh dung
        # truoc trong thu tu list (moi hon/id lon hon) thang.
        self.assertEqual(best["id"], pct["id"])
        self.assertEqual(
            services.promotion_value_for_plan(bonus, cheap), 0)
        self.assertEqual(
            services.promotion_value_for_plan(pct, cheap), 0)

    def test_auto_apply_zero_value_promotion(self):
        cheap = self.plan(price=10, months=2)
        promo = self.promo(name="KM-chi0", benefit_type="discount_percent",
                           discount_value=1, applies_to="all")
        member = self.member()
        self.assertIsNotNone(
            services.best_promotion(self.conn, cheap["id"], member["id"]))
        sub = self.subscribe(member, cheap)
        self.assertEqual(sub["promotion_id"], promo["id"])


class LegacyRawPromotionTest(_Base):
    def test_usage_limit_zero_raw_is_unlimited(self):
        plan = self.plan()
        promo = self.raw_promo(name="KM-u0", usage_limit=0)
        self.assertIsNone(promo["usage_limit"])
        self.assertEqual(promo["status"], "active")
        for _ in range(2):
            member = self.member()
            sub = self.subscribe(member, plan, promotion_id=promo["id"])
            self.assertEqual(sub["promotion_id"], promo["id"])

    def test_usage_limit_string_raw_counts(self):
        plan = self.plan()
        promo = self.raw_promo(name="KM-u1str", usage_limit="1")
        self.assertEqual(promo["usage_limit"], 1)
        first = self.member()
        self.subscribe(first, plan, promotion_id=promo["id"])
        second = self.member()
        with self.assertRaises(GymError):
            self.subscribe(second, plan, promotion_id=promo["id"])

    def test_bonus_days_string_raw(self):
        promo = self.raw_promo(name="KM-bonus-str", benefit_type="bonus_days",
                               bonus_days="7", discount_value=0)
        member = self.member()
        plan = self.plan(months=1)
        sub = self.subscribe(member, plan, promotion_id=promo["id"])
        expected_end = (
            services.subscription_end(TODAY, 1) + timedelta(days=7)
        ).isoformat()
        self.assertEqual(sub["bonus_days_applied"], 7)
        self.assertEqual(sub["end_date"], expected_end)

    def test_bonus_days_decimal_zero_string_raw(self):
        promo = self.raw_promo(name="KM-bonus-70", benefit_type="bonus_days",
                               bonus_days="7.0", discount_value=0)
        self.assertEqual(promo["status"], "active")

    def test_discount_percent_over_100_raw_is_inactive(self):
        promo = self.raw_promo(name="KM-150pct",
                               benefit_type="discount_percent",
                               discount_value="150")
        self.assertEqual(promo["status"], "inactive")

    def test_month_name_run_dates_raw_are_active(self):
        promo = self.raw_promo(name="KM-thang", start_date=month_name(-2),
                               end_date=month_name(30))
        self.assertEqual(promo["status"], "active")


class ExplicitNullMissedTest(_Base):
    def test_explicit_null_means_no_apply_and_missed_snapshot(self):
        plan = self.plan()
        promo = self.promo(name="KM-null", discount_value=50000)
        member = self.member()
        sub = self.subscribe(member, plan, promotion_id=None)
        self.assertIsNone(sub["promotion_id"])
        self.assertIn(promo["name"], self.missed(member))

    def test_promo_created_after_registration_day_is_not_missed(self):
        plan = self.plan()
        promo = self.promo(name="KM-null", discount_value=50000)
        member = self.member()
        self.subscribe(member, plan, promotion_id=None,
                       registration_date=day(-2))
        self.assertNotIn(promo["name"], self.missed(member))

    def test_promo_created_before_registration_today_is_missed(self):
        plan = self.plan()
        promo = self.promo(name="KM-null", discount_value=50000)
        member = self.member()
        self.subscribe(member, plan, promotion_id=None)
        self.assertIn(promo["name"], self.missed(member))


class ChangeReuseTest(_Base):
    def test_change_reusing_plan_specific_promo_is_rejected(self):
        old_plan = self.plan(price=300000, months=1, sessions=21)
        new_plan = self.plan(price=600000, months=3, sessions=50)
        promo = self.promo(name="KM-chi-goi-cu", discount_value=100000,
                           usage_limit=1, plan_id=old_plan["id"])
        member = self.member()
        old = self.subscribe(member, old_plan, promotion_id=promo["id"])
        with self.assertRaises(GymError):
            services.change_subscription(
                self.conn, old["id"],
                {"plan_id": new_plan["id"], "promotion_id": promo["id"]})

    def test_change_auto_does_not_pick_old_plan_specific_promo(self):
        old_plan = self.plan(price=300000, months=1, sessions=21)
        new_plan = self.plan(price=600000, months=3, sessions=50)
        promo = self.promo(name="KM-chi-goi-cu", discount_value=100000,
                           usage_limit=1, plan_id=old_plan["id"])
        member = self.member()
        old = self.subscribe(member, old_plan, promotion_id=promo["id"])
        changed = services.change_subscription(
            self.conn, old["id"], {"plan_id": new_plan["id"]})
        self.assertNotEqual(changed["promotion_id"], promo["id"])

    def test_change_reuses_own_renewal_limit1_promo(self):
        plan = self.plan(price=300000, months=1, sessions=30)
        new_plan = self.plan(price=600000, months=3, sessions=50)
        promo = self.promo(name="KM-renewal1", discount_value=50000,
                           applies_to="renewal", usage_limit=1)
        member = self.member()
        first = self.subscribe(member, plan)
        renewed = services.renew_subscription(
            self.conn, first["id"], {"promotion_id": promo["id"]})
        self.assertEqual(renewed["promotion_id"], promo["id"])
        changed = services.change_subscription(
            self.conn, renewed["id"],
            {"plan_id": new_plan["id"], "promotion_id": promo["id"]})
        self.assertEqual(changed["promotion_id"], promo["id"])

    def test_renew_reusing_own_limit1_promo_still_blocked(self):
        # Guard cho Sep quyet (vong 172): gia han khong nha suat nhu
        # doi goi, nen gia han lan hai voi promo limit 1 van bi chan.
        plan = self.plan(price=300000, months=1, sessions=30)
        promo = self.promo(name="KM-renewal1", discount_value=50000,
                           applies_to="renewal", usage_limit=1)
        member = self.member()
        first = self.subscribe(member, plan)
        renewed = services.renew_subscription(
            self.conn, first["id"], {"promotion_id": promo["id"]})
        with self.assertRaises(GymError):
            services.renew_subscription(
                self.conn, renewed["id"], {"promotion_id": promo["id"]})


class PayloadVariantTest(_Base):
    def test_camelcase_payload_and_variant_dates(self):
        promo = services.create_promotion(self.conn, {
            "name": "KM-camel", "startDate": month_name(-2),
            "endDate": vietnamese_date(30), "benefitType": "discountFixed",
            "discountValue": "50000", "appliesTo": "newMember",
            "usageLimit": "0", "planId": "0"})
        self.assertEqual(promo["benefit_type"], "discount_fixed")
        self.assertEqual(promo["applies_to"], "new_member")
        self.assertIsNone(promo["usage_limit"])
        self.assertIsNone(promo["plan_id"])
        self.assertEqual(promo["discount_value"], 50000)

    def test_update_expected_version_camelcase(self):
        promo = self.promo()
        updated = services.update_promotion(
            self.conn, promo["id"],
            {"expectedVersion": "0", "name": "KM-doi-ten"})
        self.assertEqual(updated["name"], "KM-doi-ten")
        with self.assertRaises(GymError):
            services.update_promotion(
                self.conn, promo["id"],
                {"expectedVersion": "99", "name": "KM-x"})

    def test_switch_to_bonus_days_requires_bonus_days(self):
        promo = self.promo()
        with self.assertRaises(GymError):
            services.update_promotion(
                self.conn, promo["id"], {"benefit_type": "bonus_days"})
        updated = services.update_promotion(
            self.conn, promo["id"],
            {"benefit_type": "bonus_days", "bonus_days": 7})
        self.assertEqual(updated["benefit_type"], "bonus_days")
        self.assertEqual(updated["bonus_days"], 7)
        self.assertEqual(updated["discount_value"], 0)

    def test_discount_value_bounds(self):
        base = {"name": "KM-x", "start_date": day(-1), "end_date": day(30),
                "applies_to": "all"}
        for payload in (
                {"benefit_type": "discount_fixed",
                 "discount_value": 10**12 + 1},
                {"benefit_type": "discount_percent", "discount_value": 0},
                {"benefit_type": "discount_percent", "discount_value": 101},
                {"benefit_type": "bonus_days", "bonus_days": 0},
                {"benefit_type": "bonus_days", "bonus_days": 3651}):
            with self.subTest(payload=payload):
                with self.assertRaises(GymError):
                    services.create_promotion(self.conn, {**base, **payload})

    def test_usage_limit_variants_rejected(self):
        base = {"name": "KM-x", "start_date": day(-1), "end_date": day(30),
                "benefit_type": "discount_fixed", "discount_value": 1000,
                "applies_to": "all"}
        for value in ("1.5", -1):
            with self.subTest(value=value):
                with self.assertRaises(GymError):
                    services.create_promotion(
                        self.conn, {**base, "usage_limit": value})

    def test_name_length_measured_after_nfkc(self):
        promo = services.create_promotion(self.conn, {
            "name": "ﬁ" * 50, "start_date": day(-1), "end_date": day(30),
            "benefit_type": "discount_fixed", "discount_value": 1000,
            "applies_to": "all"})
        self.assertEqual(len(promo["name"]), 100)
        with self.assertRaises(GymError):
            services.create_promotion(self.conn, {
                "name": "ﬁ" * 51, "start_date": day(-1),
                "end_date": day(30), "benefit_type": "discount_fixed",
                "discount_value": 1000, "applies_to": "all"})

    def test_promotion_id_true_still_errors(self):
        plan = self.plan()
        member = self.member()
        with self.assertRaises(GymError):
            self.subscribe(member, plan, promotion_id=True)


class BonusEndDateTest(_Base):
    def test_month_end_clamped_before_bonus(self):
        self.assertEqual(
            str(services.subscription_end(date(2026, 12, 31), 1)),
            "2027-01-30")

    def test_bonus_days_from_month_end_start(self):
        promo = self.promo(name="KM-bonus31", benefit_type="bonus_days",
                           bonus_days=7, applies_to="all")
        member = self.member()
        plan = self.plan(months=1)
        sub = self.subscribe(member, plan, promotion_id=promo["id"],
                             start_date="2026-12-31")
        self.assertEqual(sub["bonus_days_applied"], 7)
        self.assertEqual(sub["end_date"], "2027-02-06")


if __name__ == "__main__":
    unittest.main()
