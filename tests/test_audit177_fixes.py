"""Vòng rà soát 177 — phân quyền/tài khoản sâu lần mười (44/100 chuỗi 134–233).

W1 Cột thừa đời cũ lọt API: _normalize_member_data/_normalize_plan_data/
    _normalize_invoice_data/_normalize_payment_data/_product_dict/_sale_rows/
    _public_trainer/_public_pt_session/_public_class_session/
    enrich_promotion (đường get_promotion SELECT *) và list_measurements
    đều trả dict(row) nguyên văn — ALTER TABLE thêm cột legacy_secret
    là cột đó lọt qua list/get API. Các bảng đã whitelist từ trước
    (users vòng 132, audit_logs/face_events vòng 147, subscriptions/
    checkins/expenses vòng 150) vẫn giữ nguyên.
W2 PT xem được mã thiết bị DAHAHI: GET /api/settings/dahahi trả
    device_code nguyên văn cho PT, form DAHAHI trên trang Điểm danh
    (PT mở được) điền luôn mã đó vào ô "Mã thiết bị" — trong khi
    /api/device-info đã chặn PT và app_key đã trống với PT.
W3 Vai trò biến thể dấu tổ hợp không canonical: _canonical_role
    ("tra\u0301iner") trả "" nên strip_member_list_financials/
    strip_dashboard_financials không lọc gì (debt_vnd/doanh thu lọt
    cho PT) — trong khi toàn giác "ＴＲＡＩＮＥＲ" đã về trainer.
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


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit177.db")
        self.plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12})
        self.member = services.create_member(
            self.conn, {"full_name": "Hoi Vien 177", "phone": "0900017701"})
        self.sub = services.create_subscription(
            self.conn, {"member_id": self.member["id"],
                        "plan_id": self.plan["id"]})

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _add_legacy_column(self, table: str) -> None:
        self.conn.execute(
            f"ALTER TABLE {table} ADD COLUMN legacy_secret TEXT"
            " DEFAULT 'SECRET177'")
        self.conn.commit()


class WhitelistTest(_Base):
    def test_members_whitelist(self):
        self._add_legacy_column("members")
        rows = services.list_members(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertNotIn("legacy_secret", rows[0])
        self.assertEqual(rows[0]["full_name"], "Hoi Vien 177")
        self.assertIn("debt_vnd", rows[0])
        one = services.get_member(self.conn, self.member["id"])
        self.assertNotIn("legacy_secret", one)
        self.assertEqual(one["code"], self.member["code"])

    def test_plans_whitelist(self):
        self._add_legacy_column("plans")
        rows = services.list_plans(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertNotIn("legacy_secret", rows[0])
        self.assertEqual(rows[0]["price_vnd"], 300000)
        one = services.get_plan(self.conn, self.plan["id"])
        self.assertNotIn("legacy_secret", one)
        self.assertEqual(one["duration_months"], 12)

    def test_invoices_whitelist(self):
        self._add_legacy_column("invoices")
        rows = services.list_invoices(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertNotIn("legacy_secret", rows[0])
        self.assertEqual(rows[0]["total_vnd"], 300000)
        self.assertIn("member_name", rows[0])
        one = services.get_invoice(self.conn, rows[0]["id"])
        self.assertNotIn("legacy_secret", one)
        self.assertEqual(one["code"], rows[0]["code"])

    def test_payments_whitelist(self):
        self._add_legacy_column("payments")
        invoice = services.list_invoices(self.conn)[0]
        made = services.record_payment(
            self.conn, {"invoice_id": invoice["id"], "amount_vnd": 100000},
            1)
        self.assertNotIn("legacy_secret", made)
        self.assertEqual(made["amount_vnd"], 100000)
        rows = services.list_payments(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertNotIn("legacy_secret", rows[0])
        self.assertIn("member_name", rows[0])

    def test_products_and_sales_whitelist(self):
        self._add_legacy_column("products")
        self._add_legacy_column("sales")
        product = services.create_product(
            self.conn, {"name": "Nuoc 177", "price_vnd": 10000, "stock": 5})
        self.assertNotIn("legacy_secret", product)
        made = services.create_sale(
            self.conn, {"product_id": product["id"], "quantity": 1}, 1)
        self.assertNotIn("legacy_secret", made)
        self.assertEqual(made["total_vnd"], 10000)
        rows = services.list_products(self.conn)
        self.assertNotIn("legacy_secret", rows[0])
        sales = services.list_sales(self.conn)
        self.assertEqual(len(sales), 1)
        self.assertNotIn("legacy_secret", sales[0])
        self.assertEqual(sales[0]["product_name"], "Nuoc 177")
        self.assertEqual(sales[0]["product_current_name"], "Nuoc 177")

    def test_trainers_and_pt_sessions_whitelist(self):
        self._add_legacy_column("trainers")
        self._add_legacy_column("pt_sessions")
        trainer = services.create_trainer(
            self.conn, {"full_name": "PT 177", "phone": "0900017702",
                        "commission_percent": 10})
        self.assertNotIn("legacy_secret", trainer)
        rows = services.list_trainers(self.conn)
        self.assertNotIn("legacy_secret", rows[0])
        self.assertIn("commission_total_vnd", rows[0])
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        session = services.create_pt_session(
            self.conn, {"trainer_id": trainer["id"],
                        "member_id": self.member["id"],
                        "scheduled_at": f"{tomorrow} 10:00",
                        "price_vnd": 100000})
        self.assertNotIn("legacy_secret", session)
        listed = services.list_pt_sessions(self.conn)
        self.assertEqual(len(listed), 1)
        self.assertNotIn("legacy_secret", listed[0])
        self.assertEqual(listed[0]["trainer_name"], "PT 177")
        one = services.get_pt_session(self.conn, session["id"])
        self.assertNotIn("legacy_secret", one)

    def test_class_sessions_whitelist(self):
        self._add_legacy_column("class_sessions")
        trainer = services.create_trainer(
            self.conn, {"full_name": "PT 177", "phone": "0900017702",
                        "commission_percent": 10})
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        made = services.create_class_session(
            self.conn, {"title": "Lop 177", "trainer_id": trainer["id"],
                        "starts_at": f"{tomorrow} 10:00", "capacity": 10})
        self.assertNotIn("legacy_secret", made)
        rows = services.list_class_sessions(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertNotIn("legacy_secret", rows[0])
        self.assertEqual(rows[0]["booked_count"], 0)
        one = services.get_class_session(self.conn, made["id"])
        self.assertNotIn("legacy_secret", one)
        self.assertIn("bookings", one)

    def test_promotion_get_whitelist(self):
        self._add_legacy_column("promotions")
        promo = services.create_promotion(
            self.conn, {"name": "KM 177", "benefit_type": "discount_percent",
                        "discount_value": 10,
                        "start_date": date.today().isoformat(),
                        "end_date": (date.today() + timedelta(days=30)).isoformat()})
        one = services.get_promotion(self.conn, promo["id"])
        self.assertNotIn("legacy_secret", one)
        self.assertEqual(one["name"], "KM 177")
        self.assertIn("status", one)
        rows = services.list_promotions(self.conn)
        self.assertNotIn("legacy_secret", rows[0])

    def test_measurements_whitelist(self):
        self._add_legacy_column("member_measurements")
        services.add_measurement(
            self.conn, self.member["id"],
            {"weight_kg": 70, "height_cm": 175})
        rows = services.list_measurements(self.conn, self.member["id"])
        self.assertEqual(len(rows), 1)
        self.assertNotIn("legacy_secret", rows[0])
        self.assertEqual(rows[0]["weight_kg"], 70)
        self.assertIn("bmi", rows[0])


class TrainerDeviceCodeTest(_Base):
    def _configure_dahahi(self):
        services.set_setting(self.conn, "dahahi_device_code", "DEV177")
        services.set_setting(self.conn, "dahahi_app_key", "APPKEY177")
        services.set_setting(self.conn, "dahahi_domain", "https://scanner.local/api")
        self.conn.commit()

    def test_trainer_device_code_blank(self):
        self._configure_dahahi()
        got = services.get_dahahi_settings(self.conn, for_role="trainer")
        self.assertEqual(got["device_code"], "")
        self.assertEqual(got["app_key"], "")

    def test_staff_and_admin_still_see_device_code(self):
        self._configure_dahahi()
        self.assertEqual(
            services.get_dahahi_settings(self.conn, for_role="staff")["device_code"],
            "DEV177")
        self.assertEqual(
            services.get_dahahi_settings(self.conn, for_role="admin")["device_code"],
            "DEV177")


class CanonicalRoleTest(_Base):
    def test_combining_mark_role_canonicalizes(self):
        self.assertEqual(services._canonical_role("tra\u0301iner"), "trainer")
        self.assertEqual(services._canonical_role("ＴＲＡＩＮＥＲ"), "trainer")
        self.assertEqual(services._canonical_role("adm\u0301in"), "admin")
        self.assertEqual(services._canonical_role("manager"), "")

    def test_combining_mark_role_strips_financials(self):
        member = {"debt_vnd": 300000, "address": "123 Duong A",
                  "birth_date": "1990-05-05", "note": "rieng"}
        stripped = services.strip_member_list_financials(
            [member], "tra\u0301iner")
        self.assertEqual(stripped[0]["debt_vnd"], 0)
        self.assertEqual(stripped[0]["address"], "")
        self.assertIsNone(stripped[0]["birth_date"])
        dash = services.strip_dashboard_financials(
            {"revenue_today_vnd": 500000, "revenue_month_vnd": 500000,
             "revenue_year_vnd": 500000, "low_stock_products": [{"name": "x"}],
             "expiring_soon": [{"phone": "090"}], "trials": [], "birthdays": []},
            "tra\u0301iner")
        self.assertEqual(dash["revenue_today_vnd"], 0)
        self.assertEqual(dash["low_stock_products"], [])
        self.assertEqual(dash["expiring_soon"][0]["phone"], "")


if __name__ == "__main__":
    unittest.main()
