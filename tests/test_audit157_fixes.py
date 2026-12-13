"""Vòng rà soát 157 — khuyến mại sâu lần chín.

FG1 Đếm suất trong list_promotions dùng ngày thô của UNION: đăng ký có
    ngày bắt đầu/hết hạn dạng tên tháng ("10 Dec 2026") chèn lúc app
    đang chạy thì _safe_parse_date trả None nên không được đếm, bảng
    khuyến mại hiện "Đã dùng 0/1" và nút Đăng ký vẫn hiện, trong khi
    get_promotion (qua _promotion_used_count + _subscription_rows đã
    chuẩn hóa ngày) tính đã hết suất và best_promotion từ chối áp dụng.
    Tổng quan cũng hiện chương trình đã hết suất vì dùng list này.
FG2 Số liệu khuyến mại lưu dạng bảng tính ("100.000,00", "100,0",
    "100 000", chữ số Ả Rập) hiện đúng số qua _legacy_stored_int
    nhưng _promotion_values_valid (qua _stored_int_or_none) coi rác
    nên chương trình inactive, không tự áp dụng được.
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


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def month_name(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).strftime("%d %b %Y")


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit157.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member157 {self.seq}",
            "phone": f"0900157{self.seq:03d}",
        })

    def plan(self):
        return services.create_plan(self.conn, {
            "price_vnd": 300000, "duration_months": 1})

    def promo(self, **kw):
        payload = {
            "name": "Promo157", "start_date": day(-1), "end_date": day(30),
            "benefit_type": "discount_fixed", "discount_value": 100000,
            "applies_to": "all", "usage_limit": 1,
        }
        payload.update(kw)
        return services.create_promotion(self.conn, payload)

    def raw_promo(self, name, **fields):
        data = {
            "name": name, "start_date": day(-1), "end_date": day(30),
            "plan_id": None, "benefit_type": "discount_fixed",
            "discount_value": 100000, "bonus_days": 0,
            "applies_to": "all", "is_active": 1, "usage_limit": None,
        }
        data.update(fields)
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(
            "INSERT INTO promotions(name, start_date, end_date, plan_id,"
            " benefit_type, discount_value, bonus_days, applies_to,"
            " is_active, usage_limit, version)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (data["name"], data["start_date"], data["end_date"],
             data["plan_id"], data["benefit_type"], data["discount_value"],
             data["bonus_days"], data["applies_to"], data["is_active"],
             data["usage_limit"]))
        self.conn.commit()
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")
        promo_id = self.conn.execute(
            "SELECT id FROM promotions WHERE name = ?", (name,)).fetchone()[0]
        return services.get_promotion(self.conn, promo_id)

    def subscribe_with_promo(self, promo, plan):
        member = self.member()
        return services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": promo["id"]})

    def raw_update_subscription(self, sub_id, **fields):
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        assignments = ", ".join(f"{name} = ?" for name in fields)
        self.conn.execute(
            f"UPDATE subscriptions SET {assignments} WHERE id = ?",
            (*fields.values(), sub_id))
        self.conn.commit()
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")

    def listed(self, promo_id):
        rows = services.list_promotions(self.conn)
        return [p for p in rows if p["id"] == promo_id][0]


class ListUsedCountVariantDatesTest(_Base):
    def test_end_date_month_name_counts(self):
        promo = self.promo()
        plan = self.plan()
        sub = self.subscribe_with_promo(promo, plan)
        self.raw_update_subscription(
            sub["id"], start_date=month_name(-1), end_date=month_name(9))
        listed = self.listed(promo["id"])
        self.assertEqual(listed["used_count"], 1)
        self.assertTrue(listed["usage_exhausted"])
        gotten = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(gotten["used_count"], listed["used_count"])

    def test_start_date_month_name_only_counts(self):
        promo = self.promo()
        plan = self.plan()
        sub = self.subscribe_with_promo(promo, plan)
        self.raw_update_subscription(sub["id"], start_date=month_name(-1))
        listed = self.listed(promo["id"])
        self.assertEqual(listed["used_count"], 1)
        self.assertTrue(listed["usage_exhausted"])

    def test_month_name_with_time_tail_counts(self):
        promo = self.promo()
        plan = self.plan()
        sub = self.subscribe_with_promo(promo, plan)
        self.raw_update_subscription(
            sub["id"], start_date=month_name(-1) + " 10:00:00",
            end_date=month_name(9) + " 10:00:00")
        listed = self.listed(promo["id"])
        self.assertEqual(listed["used_count"], 1)
        self.assertTrue(listed["usage_exhausted"])

    def test_expired_month_name_end_releases_slot(self):
        promo = self.promo()
        plan = self.plan()
        sub = self.subscribe_with_promo(promo, plan)
        self.raw_update_subscription(
            sub["id"], start_date=month_name(-10), end_date=month_name(-6))
        listed = self.listed(promo["id"])
        self.assertEqual(listed["used_count"], 0)
        self.assertFalse(listed["usage_exhausted"])

    def test_cancelled_variant_subscription_releases_slot(self):
        promo = self.promo()
        plan = self.plan()
        sub = self.subscribe_with_promo(promo, plan)
        self.raw_update_subscription(
            sub["id"], start_date=month_name(-1), end_date=month_name(9),
            status="cancelled")
        listed = self.listed(promo["id"])
        self.assertEqual(listed["used_count"], 0)
        self.assertFalse(listed["usage_exhausted"])

    def test_dashboard_hides_exhausted_variant_promo(self):
        promo = self.promo()
        plan = self.plan()
        sub = self.subscribe_with_promo(promo, plan)
        self.raw_update_subscription(
            sub["id"], start_date=month_name(-1), end_date=month_name(9))
        shown = services.dashboard(self.conn)["active_promotions"]
        self.assertNotIn(promo["id"], [p["id"] for p in shown])

    def test_iso_dates_still_count(self):
        promo = self.promo()
        plan = self.plan()
        self.subscribe_with_promo(promo, plan)
        listed = self.listed(promo["id"])
        self.assertEqual(listed["used_count"], 1)
        self.assertTrue(listed["usage_exhausted"])


class SpreadsheetNumberValuesTest(_Base):
    def test_discount_grouped_with_decimal_zero_active(self):
        promo = self.raw_promo("P157-grouped", discount_value="100.000,00")
        self.assertEqual(promo["discount_value"], 100000)
        self.assertTrue(promo["values_valid"])
        self.assertEqual(promo["status"], "active")

    def test_discount_decimal_comma_zero_active(self):
        promo = self.raw_promo("P157-comma", discount_value="100,0")
        self.assertEqual(promo["discount_value"], 100)
        self.assertEqual(promo["status"], "active")

    def test_discount_space_grouped_active(self):
        promo = self.raw_promo("P157-space", discount_value="100 000")
        self.assertEqual(promo["discount_value"], 100000)
        self.assertEqual(promo["status"], "active")

    def test_discount_arabic_digits_active(self):
        promo = self.raw_promo("P157-arabic", discount_value="١٠٠٠٠٠")
        self.assertEqual(promo["discount_value"], 100000)
        self.assertEqual(promo["status"], "active")

    def test_bonus_days_decimal_zero_active(self):
        promo = self.raw_promo(
            "P157-bonus", benefit_type="bonus_days", discount_value=0,
            bonus_days="7,0")
        self.assertEqual(promo["bonus_days"], 7)
        self.assertEqual(promo["status"], "active")

    def test_usage_limit_decimal_zero_active(self):
        promo = self.raw_promo("P157-limit", usage_limit="2,0")
        self.assertEqual(promo["usage_limit"], 2)
        self.assertEqual(promo["status"], "active")

    def test_best_promotion_picks_spreadsheet_value_promo(self):
        self.raw_promo("P157-best", discount_value="100.000,00")
        plan = self.plan()
        best = services.best_promotion(conn=self.conn, plan_id=plan["id"],
                                       member_id=self.member()["id"])
        self.assertIsNotNone(best)
        self.assertEqual(best["name"], "P157-best")

    def test_true_decimal_still_invalid(self):
        promo = self.raw_promo("P157-decimal", discount_value="100.5")
        self.assertEqual(promo["status"], "inactive")

    def test_garbage_value_still_invalid(self):
        promo = self.raw_promo("P157-garbage", discount_value="abc")
        self.assertEqual(promo["status"], "inactive")

    def test_percent_over_100_decimal_still_invalid(self):
        promo = self.raw_promo(
            "P157-percent", benefit_type="discount_percent",
            discount_value="150,0")
        self.assertEqual(promo["status"], "inactive")


class MigrationSpreadsheetValuesTest(unittest.TestCase):
    def test_reopen_normalizes_spreadsheet_discount(self):
        tmp = tempfile.TemporaryDirectory()
        db_path = Path(tmp.name) / "audit157-migrate.db"
        conn = init_db(db_path)
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute(
            "INSERT INTO promotions(name, start_date, end_date, plan_id,"
            " benefit_type, discount_value, bonus_days, applies_to,"
            " is_active, usage_limit, version)"
            " VALUES ('Mig157', ?, ?, NULL, 'discount_fixed',"
            " '100.000,00', 0, 'all', 1, NULL, 1)",
            (day(-1), day(30)))
        conn.commit()
        conn.close()
        reopened = init_db(db_path)
        try:
            stored = reopened.execute(
                "SELECT discount_value FROM promotions"
                " WHERE name = 'Mig157'").fetchone()[0]
            self.assertEqual(stored, 100000)
            promo_id = reopened.execute(
                "SELECT id FROM promotions"
                " WHERE name = 'Mig157'").fetchone()[0]
            promo = services.get_promotion(reopened, promo_id)
            self.assertEqual(promo["status"], "active")
        finally:
            reopened.close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
