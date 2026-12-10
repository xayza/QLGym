"""Vòng 38: tiền/hóa đơn/thu chi sâu.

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


class Audit38Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(
            self.conn,
            {"full_name": f"Hội Viên {self.seq}", "phone": f"09000038{self.seq:02d}"},
        )

    def plan(self, price=300000, months=1):
        return services.create_plan(
            self.conn, {"price_vnd": price, "duration_months": months}
        )

    def subscribe(self, member, plan, start=None):
        sub = services.create_subscription(
            self.conn,
            {
                "member_id": member["id"],
                "plan_id": plan["id"],
                "start_date": (start or TODAY).isoformat(),
                "promotion_id": None,
            },
        )
        invoice = services.list_invoices(self.conn, member["id"])[0]
        return sub, invoice


class MoneyTextPayloadTest(Audit38Base):
    def test_payment_note_must_be_text_and_capped(self):
        member = self.member()
        _, invoice = self.subscribe(member, self.plan())
        for note in (["x"], {"x": 1}, True, "x" * 1001):
            with self.subTest(note=type(note).__name__):
                with self.assertRaises(services.GymError):
                    services.record_payment(
                        self.conn,
                        {"invoice_id": invoice["id"], "amount_vnd": 1000, "note": note},
                    )
        # Không phiếu nào lọt vào DB từ các lần thử trên.
        self.assertEqual(services.list_payments(self.conn), [])
        ok = services.record_payment(
            self.conn,
            {"invoice_id": invoice["id"], "amount_vnd": 1000, "note": "  tiền mặt  "},
        )
        self.assertEqual(ok["note"], "tiền mặt")

    def test_expense_category_and_note_must_be_text_and_capped(self):
        base = {"category": "Điện", "amount_vnd": 1000, "spent_on": TODAY.isoformat()}
        for payload in (
            {**base, "category": ["Điện"]},
            {**base, "category": "x" * 101},
            {**base, "note": ["x"]},
            {**base, "note": "x" * 1001},
        ):
            with self.subTest(payload=str(payload)[:40]):
                with self.assertRaises(services.GymError):
                    services.create_expense(self.conn, payload)
        self.assertEqual(services.list_expenses(self.conn), [])
        ok = services.create_expense(self.conn, {**base, "category": "  Điện  "})
        self.assertEqual(ok["category"], "Điện")


class MoneyIdTypeTest(Audit38Base):
    def test_bool_and_huge_ids_do_not_touch_money_rows(self):
        member = self.member()
        _, invoice = self.subscribe(member, self.plan())
        payment = services.record_payment(
            self.conn, {"invoice_id": invoice["id"], "amount_vnd": 100000}
        )
        expense = services.create_expense(
            self.conn,
            {"category": "Điện", "amount_vnd": 5000, "spent_on": TODAY.isoformat()},
        )
        product = services.create_product(
            self.conn, {"name": "Nước", "price_vnd": 10000, "stock": 5}
        )
        sale = services.create_sale(
            self.conn, {"product_id": product["id"], "quantity": 1}
        )
        # bool True == id 1 trong SQLite: xóa phiếu thu/chi phí/đơn bán
        # bằng True trước đây xóa nhầm bản ghi #1 thật.
        for fn, bad in (
            (services.delete_payment, True),
            (services.delete_payment, 10**30),
            (services.delete_expense, True),
            (services.delete_expense, 10**30),
            (services.cancel_sale, True),
            (services.cancel_sale, 10**30),
            (services.get_invoice, True),
            (services.get_invoice, 10**30),
        ):
            with self.subTest(fn=fn.__name__, bad=bad):
                with self.assertRaises(services.GymError):
                    fn(self.conn, bad)
        with self.assertRaises(services.GymError):
            services.list_invoices(self.conn, True)
        with self.assertRaises(services.GymError):
            services.list_invoices(self.conn, 10**30)
        # Mọi bản ghi tiền còn nguyên.
        self.assertEqual(len(services.list_payments(self.conn)), 1)
        self.assertEqual(
            services.list_invoices(self.conn, member["id"])[0]["paid_vnd"], 100000
        )
        self.assertEqual(len(services.list_expenses(self.conn)), 1)
        self.assertEqual(len(services.list_sales(self.conn)), 1)
        self.assertEqual(payment["id"], 1)
        self.assertEqual(expense["id"], 1)
        self.assertEqual(sale["id"], 1)


class ExpenseFilterDateTest(Audit38Base):
    def test_list_expenses_rejects_garbage_dates(self):
        services.create_expense(
            self.conn,
            {"category": "Điện", "amount_vnd": 5000, "spent_on": TODAY.isoformat()},
        )
        for args in (("garbage", ""), ("", "2026-99-99"), ("2026-02-30", "")):
            with self.subTest(args=args):
                with self.assertRaises(services.GymError):
                    services.list_expenses(self.conn, *args)
        yesterday = (TODAY - timedelta(days=1)).isoformat()
        self.assertEqual(len(services.list_expenses(self.conn, yesterday, "")), 1)
        self.assertEqual(len(services.list_expenses(self.conn, "", yesterday)), 0)


class ReconciliationTest(Audit38Base):
    def test_dashboard_report_bell_profile_agree_after_partial_and_cancel(self):
        member = self.member()
        sub, invoice = self.subscribe(member, self.plan())
        services.record_payment(
            self.conn, {"invoice_id": invoice["id"], "amount_vnd": 100000}
        )
        # Thu một phần: nợ hồ sơ = nợ hóa đơn = chuông.
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["member"]["debt_vnd"], 200000)
        self.assertEqual(detail["invoices"][0]["debt_vnd"], 200000)
        bell = [n for n in services.get_notifications(self.conn) if n["kind"] == "debt"]
        self.assertEqual(len(bell), 1)
        self.assertIn("200.000", bell[0]["title"])
        # Hủy gói: hoàn phần chưa dùng, nợ về 0 mọi nơi, doanh thu ròng khớp.
        result = services.cancel_subscription(self.conn, sub["id"], {})
        self.assertGreater(result["refund_vnd"], 0)
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["member"]["debt_vnd"], 0)
        self.assertEqual(detail["invoices"][0]["debt_vnd"], 0)
        self.assertEqual(
            [n for n in services.get_notifications(self.conn) if n["kind"] == "debt"],
            [],
        )
        dashboard = services.dashboard(self.conn)
        report = services.report_summary(self.conn)
        self.assertEqual(dashboard["revenue_today_vnd"], report["revenue_vnd"])
        self.assertEqual(
            report["revenue_vnd"],
            report["membership_revenue_vnd"] - report["refunds_vnd"],
        )
        kept = detail["invoices"][0]["paid_vnd"]
        self.assertEqual(report["revenue_vnd"], kept)

    def test_overdue_boundary_and_paid_invoice_not_overdue(self):
        member = self.member()
        _, invoice = self.subscribe(member, self.plan())
        for due, expected in (
            (TODAY - timedelta(days=1), True),
            (TODAY, False),
            (TODAY + timedelta(days=1), False),
        ):
            self.conn.execute(
                "UPDATE invoices SET due_date = ? WHERE id = ?",
                (due.isoformat(), invoice["id"]),
            )
            self.conn.commit()
            item = services.list_invoices(self.conn, member["id"])[0]
            self.assertEqual(item["overdue"], expected, due)
        services.record_payment(
            self.conn, {"invoice_id": invoice["id"], "amount_vnd": 300000}
        )
        self.conn.execute(
            "UPDATE invoices SET due_date = ? WHERE id = ?",
            ((TODAY - timedelta(days=5)).isoformat(), invoice["id"]),
        )
        self.conn.commit()
        item = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(item["status"], "paid")
        self.assertFalse(item["overdue"])


if __name__ == "__main__":
    unittest.main()
