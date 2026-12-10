"""Vòng rà soát 83 — tiền/hóa đơn sâu lần bốn.

BX1 Số tiền/trạng thái hóa đơn đời cũ dạng chữ/số thực/âm/vượt trần,
    discount/credit/cancel_wipe vượt nhau và paid_vnd lệch phiếu thu/
    hoàn tiền làm công nợ hội viên lệch hóa đơn, biên nhận cộng thừa,
    hóa đơn đã hủy viết hoa vẫn thu/xóa phiếu được.
BX2 Phiếu thu/hoàn/bán hàng/chi phí đời cũ âm/chữ/số thực và phương
    thức viết hoa/thừa khoảng trắng làm doanh thu âm/lẻ, báo cáo theo
    phương thức tách dòng, xóa phiếu/chi phí vỡ ValueError thô.
BX3 Xóa phiếu thu của hóa đơn đã có hoàn tiền (nhưng chưa hủy hẳn)
    làm doanh thu âm đúng khoản hoàn và công nợ tăng sai.
BX4 Giờ thu tiền đời cũ dạng slash/compact biến mất khỏi doanh thu,
    giờ rác thành "lần thanh toán gần nhất" trên biên nhận/hồ sơ.
BX5 Hóa đơn đã hủy nhưng gói còn active vẫn cấp credit khi đổi gói và
    hoàn tiền lần hai khi hủy gói.
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = services.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit83.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member83 {self.seq}",
            "phone": f"09000083{self.seq:02d}",
        })

    def plan(self, months=1, price=300000):
        return services.create_plan(self.conn, {
            "price_vnd": price, "duration_months": months})

    def subscribe(self, member, plan, pay=0):
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None, "start_date": TODAY.isoformat()})
        invoice = self.invoice_of(sub["id"])
        if pay:
            services.record_payment(self.conn, {
                "invoice_id": invoice["id"], "amount_vnd": pay})
            invoice = self.invoice_of(sub["id"])
        return sub, invoice

    def invoice_of(self, subscription_id):
        return dict(self.conn.execute(
            "SELECT * FROM invoices WHERE subscription_id = ?"
            " ORDER BY id DESC LIMIT 1", (subscription_id,)).fetchone())

    def reopen(self):
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)


class LegacyInvoiceMoneyTest(_Base):
    def test_text_amounts_components_and_paid_recomputed_on_open(self):
        member = self.member()
        _sub, invoice = self.subscribe(member, self.plan(), pay=100000)
        self.conn.execute(
            "UPDATE invoices SET total_vnd = '300000', discount_vnd = '0',"
            " credit_vnd = '999999', cancel_wipe_vnd = '888888',"
            " paid_vnd = '0', status = 'paid' WHERE id = ?",
            (invoice["id"],))
        self.reopen()
        listed = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(listed["total_vnd"], 300000)
        self.assertEqual(listed["discount_vnd"], 0)
        self.assertEqual(listed["credit_vnd"], 0)
        self.assertEqual(listed["cancel_wipe_vnd"], 0)
        # paid_vnd suy lại từ phiếu thu trừ hoàn tiền, không tin cột cũ.
        self.assertEqual(listed["paid_vnd"], 100000)
        self.assertEqual(listed["status"], "partial")
        self.assertEqual(listed["debt_vnd"], 200000)
        self.assertEqual(
            services.get_member(self.conn, member["id"])["debt_vnd"], 200000)

    def test_real_huge_and_garbage_amounts_do_not_split_debt(self):
        cases = (
            (300000.9, 100000.9, 10000.9),
            (10**18, 10**17, 10**14),
            ("abc", "x", "w"),
        )
        for total, discount, paid in cases:
            with self.subTest(total=total):
                member = self.member()
                _sub, invoice = self.subscribe(
                    member, self.plan(months=1 + self.seq))
                self.conn.execute(
                    "UPDATE invoices SET total_vnd = ?, discount_vnd = ?,"
                    " paid_vnd = ?, status = 'partial' WHERE id = ?",
                    (total, discount, paid, invoice["id"]))
                self.reopen()
                listed = services.list_invoices(self.conn, member["id"])[0]
                self.assertEqual(listed["total_vnd"], 0)
                self.assertEqual(listed["discount_vnd"], 0)
                self.assertEqual(listed["paid_vnd"], 0)
                self.assertEqual(listed["debt_vnd"], 0)
                self.assertEqual(
                    services.get_member(
                        self.conn, member["id"])["debt_vnd"], 0)

    def test_discount_components_clamped_to_total(self):
        member = self.member()
        _sub, invoice = self.subscribe(member, self.plan())
        self.conn.execute(
            "UPDATE invoices SET discount_vnd = 500000,"
            " credit_vnd = 600000, cancel_wipe_vnd = 700000"
            " WHERE id = ?", (invoice["id"],))
        self.reopen()
        listed = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(listed["discount_vnd"], 300000)
        self.assertEqual(listed["credit_vnd"], 300000)
        self.assertEqual(listed["cancel_wipe_vnd"], 0)
        self.assertEqual(listed["status"], "paid")
        self.assertEqual(listed["debt_vnd"], 0)

    def test_status_rederived_and_paid_mismatch_reconciled(self):
        member = self.member()
        _sub, invoice = self.subscribe(member, self.plan(), pay=300000)
        self.conn.execute(
            "UPDATE invoices SET status = 'unpaid' WHERE id = ?",
            (invoice["id"],))
        other = self.member()
        _sub2, invoice2 = self.subscribe(
            other, self.plan(months=3, price=800000))
        self.conn.execute(
            "UPDATE invoices SET paid_vnd = 200000, status = 'paid'"
            " WHERE id = ?", (invoice2["id"],))
        self.reopen()
        first = services.list_invoices(self.conn, member["id"])[0]
        second = services.list_invoices(self.conn, other["id"])[0]
        self.assertEqual(first["status"], "paid")
        self.assertEqual(first["debt_vnd"], 0)
        # Không có phiếu thu thì paid_vnd cũ không được giữ công nợ thấp
        # hơn doanh thu đã ghi: nợ quay về đủ giá gói.
        self.assertEqual(second["paid_vnd"], 0)
        self.assertEqual(second["status"], "unpaid")
        self.assertEqual(second["debt_vnd"], 800000)
        self.assertEqual(
            services.get_member(self.conn, other["id"])["debt_vnd"], 800000)

    def test_cancelled_status_variant_normalized_on_open(self):
        self.conn.close()
        path = Path(self.tmp.name) / "old83.db"
        raw = sqlite3.connect(path)
        raw.executescript("""
            CREATE TABLE members(id INTEGER PRIMARY KEY, full_name TEXT,
                phone TEXT);
            CREATE TABLE plans(id INTEGER PRIMARY KEY, name TEXT,
                duration_months INTEGER, price_vnd INTEGER);
            CREATE TABLE subscriptions(id INTEGER PRIMARY KEY,
                member_id INTEGER, plan_id INTEGER, start_date TEXT,
                end_date TEXT, status TEXT);
            CREATE TABLE invoices(id INTEGER PRIMARY KEY, member_id INTEGER,
                subscription_id INTEGER, total_vnd, discount_vnd, paid_vnd,
                status TEXT, issued_at TEXT);
            CREATE TABLE payments(id INTEGER PRIMARY KEY, invoice_id INTEGER,
                amount_vnd, method TEXT, paid_at TEXT);
        """)
        raw.execute("INSERT INTO members VALUES(1, 'Old', '0901')")
        raw.execute("INSERT INTO plans VALUES(1, '1 tháng', 1, 300000)")
        raw.execute(
            "INSERT INTO subscriptions VALUES(1, 1, 1, ?, ?, 'active')",
            (TODAY.isoformat(), TODAY.isoformat()))
        raw.execute(
            "INSERT INTO invoices VALUES(1, 1, 1, 300000, 0, 0,"
            " ' Cancelled ', CURRENT_TIMESTAMP)")
        raw.execute(
            "INSERT INTO payments VALUES(1, 1, 100000, 'cash',"
            " CURRENT_TIMESTAMP)")
        raw.commit()
        raw.close()
        self.conn = init_db(path)
        listed = services.list_invoices(self.conn)[0]
        self.assertEqual(listed["status"], "cancelled")
        self.assertEqual(listed["paid_vnd"], 100000)
        self.assertEqual(listed["debt_vnd"], 0)
        self.assertEqual(services.get_member(self.conn, 1)["debt_vnd"], 0)
        with self.assertRaises(services.GymError):
            services.record_payment(self.conn, {
                "invoice_id": 1, "amount_vnd": 1000})
        with self.assertRaises(services.GymError):
            services.delete_payment(self.conn, 1)


class LegacyMoneyRowsTest(_Base):
    def test_legacy_money_rows_normalized_on_open(self):
        self.conn.close()
        path = Path(self.tmp.name) / "oldrows83.db"
        raw = sqlite3.connect(path)
        raw.executescript("""
            CREATE TABLE members(id INTEGER PRIMARY KEY, full_name TEXT,
                phone TEXT);
            CREATE TABLE plans(id INTEGER PRIMARY KEY, name TEXT,
                duration_months INTEGER, price_vnd INTEGER);
            CREATE TABLE subscriptions(id INTEGER PRIMARY KEY,
                member_id INTEGER, plan_id INTEGER, start_date TEXT,
                end_date TEXT, status TEXT);
            CREATE TABLE invoices(id INTEGER PRIMARY KEY, member_id INTEGER,
                subscription_id INTEGER, total_vnd, discount_vnd, paid_vnd,
                status TEXT, issued_at TEXT);
            CREATE TABLE payments(id INTEGER PRIMARY KEY, invoice_id INTEGER,
                amount_vnd, method TEXT, paid_at TEXT);
            CREATE TABLE refunds(id INTEGER PRIMARY KEY, invoice_id INTEGER,
                member_id INTEGER, amount_vnd, created_at TEXT);
            CREATE TABLE sales(id INTEGER PRIMARY KEY, product_id INTEGER,
                member_id INTEGER, quantity INTEGER, total_vnd, method TEXT,
                created_at TEXT);
            CREATE TABLE expenses(id INTEGER PRIMARY KEY, spent_on TEXT,
                category TEXT, amount_vnd, note TEXT);
        """)
        raw.execute("INSERT INTO members VALUES(1, 'Old', '0901')")
        raw.execute("INSERT INTO plans VALUES(1, '1 tháng', 1, 300000)")
        raw.execute(
            "INSERT INTO subscriptions VALUES(1, 1, 1, ?, ?, 'active')",
            (TODAY.isoformat(), TODAY.isoformat()))
        raw.execute(
            "INSERT INTO invoices VALUES(1, 1, 1, 300000, 0, 0, 'unpaid',"
            " CURRENT_TIMESTAMP)")
        payments = (
            (1, 100000, "Cash"), (2, -50000, "cash"), (3, "abc", " cash "),
            (4, 50000.9, "bank"), (5, 50000, " transfer "),
        )
        for payment_id, amount, method in payments:
            raw.execute(
                "INSERT INTO payments VALUES(?, 1, ?, ?, CURRENT_TIMESTAMP)",
                (payment_id, amount, method))
        raw.execute(
            "INSERT INTO refunds VALUES(1, 1, 1, -20000, CURRENT_TIMESTAMP)")
        raw.execute(
            "INSERT INTO sales VALUES(1, 999, 1, 1, -30000, 'Cash',"
            " CURRENT_TIMESTAMP)")
        raw.execute(
            "INSERT INTO expenses VALUES(1, ?, 'X', -40000, '')",
            (TODAY.isoformat(),))
        raw.commit()
        raw.close()
        self.conn = init_db(path)

        report = services.report_summary(
            self.conn, (TODAY - timedelta(days=2)).isoformat(),
            (TODAY + timedelta(days=2)).isoformat())
        self.assertEqual(report["membership_revenue_vnd"], 150000)
        self.assertEqual(report["pos_revenue_vnd"], 0)
        self.assertEqual(report["refunds_vnd"], 0)
        self.assertEqual(report["expenses_vnd"], 0)
        self.assertEqual(report["revenue_vnd"], 150000)
        self.assertEqual(report["profit_vnd"], 150000)
        self.assertEqual(
            sum(row["revenue_vnd"] for row in report["by_plan"]), 150000)
        by_method = {row["method"]: row["total_vnd"]
                     for row in report["by_method"]}
        self.assertEqual(by_method.get("cash"), 100000)
        self.assertEqual(by_method.get("transfer"), 50000)
        self.assertEqual(
            services.dashboard(self.conn)["revenue_today_vnd"], 150000)
        listed = services.list_invoices(self.conn)[0]
        self.assertEqual(listed["paid_vnd"], 150000)
        self.assertEqual(listed["debt_vnd"], 150000)

        # Xóa phiếu/chi phí số tiền rác không vỡ ValueError thô.
        self.assertTrue(services.delete_payment(self.conn, 3)["deleted"])
        self.assertTrue(services.delete_expense(self.conn, 1)["ok"])


class DeletePaymentRefundGuardTest(_Base):
    def test_delete_payment_blocked_when_invoice_has_refund(self):
        member = self.member()
        _sub, invoice = self.subscribe(member, self.plan(), pay=200000)
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd, reason)"
            " VALUES (?, ?, 100000, 'legacy')",
            (invoice["id"], member["id"]))
        self.conn.execute(
            "UPDATE invoices SET paid_vnd = 100000, status = 'partial'"
            " WHERE id = ?", (invoice["id"],))
        self.conn.commit()
        payment = dict(self.conn.execute("SELECT * FROM payments").fetchone())
        with self.assertRaises(services.GymError):
            services.delete_payment(self.conn, payment["id"])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0],
            1)
        self.assertEqual(
            services.list_invoices(self.conn, member["id"])[0]["debt_vnd"],
            200000)
        self.assertEqual(services.report_summary(self.conn)["revenue_vnd"],
                         100000)


class LegacyMoneyTimestampTest(_Base):
    def test_slash_compact_timestamps_count_and_garbage_not_last_paid(self):
        member = self.member()
        _sub, invoice = self.subscribe(member, self.plan())
        # Giờ tương đối trong quá khứ: ghi cứng 10:00/11:00 hôm nay thì
        # chạy suite buổi sáng ở múi giờ khác thành khoản tương lai.
        local_now = datetime.now()
        z_moment = datetime.now(timezone.utc) - timedelta(minutes=30)
        rows = (
            (10000, f"{local_now - timedelta(hours=2):%d/%m/%Y %H:%M:%S}"),
            (20000, f"{local_now - timedelta(hours=1):%Y%m%d %H%M%S}"),
            (30000, z_moment.strftime("%Y-%m-%dT%H:%M:%SZ")),
            (40000, "garbage"),
            (50000, ""),
        )
        for amount, paid_at in rows:
            self.conn.execute(
                "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
                " VALUES (?, ?, 'cash', ?)",
                (invoice["id"], amount, paid_at))
        self.reopen()
        report = services.report_summary(
            self.conn, (TODAY - timedelta(days=2)).isoformat(),
            (TODAY + timedelta(days=2)).isoformat())
        self.assertEqual(report["membership_revenue_vnd"], 60000)
        listed = services.list_invoices(self.conn, member["id"])[0]
        self.assertTrue(listed["last_paid_at"].startswith(
            z_moment.astimezone().date().isoformat()))
        payments = services.list_payments(self.conn)
        self.assertEqual(payments[0]["amount_vnd"], 30000)
        self.assertEqual(
            {row["amount_vnd"] for row in payments[-2:]}, {40000, 50000})


class CancelledInvoiceChainTest(_Base):
    def test_change_with_cancelled_invoice_grants_no_credit(self):
        member = self.member()
        sub, invoice = self.subscribe(member, self.plan(), pay=300000)
        self.conn.execute(
            "UPDATE invoices SET status = 'cancelled' WHERE id = ?",
            (invoice["id"],))
        self.conn.commit()
        changed = services.change_subscription(
            self.conn, sub["id"],
            {"plan_id": self.plan(months=3, price=800000)["id"],
             "promotion_id": None})
        new_invoice = self.invoice_of(changed["id"])
        self.assertEqual(new_invoice["credit_vnd"], 0)
        self.assertEqual(new_invoice["discount_vnd"], 0)
        self.assertEqual(
            services.get_member(self.conn, member["id"])["debt_vnd"], 800000)

    def test_cancel_with_cancelled_invoice_refunds_nothing_twice(self):
        member = self.member()
        sub, invoice = self.subscribe(member, self.plan(), pay=300000)
        self.conn.execute(
            "UPDATE invoices SET status = 'cancelled' WHERE id = ?",
            (invoice["id"],))
        self.conn.commit()
        result = services.cancel_subscription(self.conn, sub["id"], {})
        self.assertEqual(result["refund_vnd"], 0)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM refunds").fetchone()[0],
            0)
        self.assertEqual(self.invoice_of(sub["id"])["paid_vnd"], 300000)


class InSessionMoneyGarbageTest(_Base):
    def test_delete_garbage_amount_rows_do_not_crash_raw(self):
        member = self.member()
        _sub, invoice = self.subscribe(member, self.plan())
        cur = self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method)"
            " VALUES (?, 'abc', 'cash')", (invoice["id"],))
        payment_id = int(cur.lastrowid)
        cur = self.conn.execute(
            "INSERT INTO expenses(spent_on, category, amount_vnd)"
            " VALUES (?, 'X', 'abc')", (TODAY.isoformat(),))
        expense_id = int(cur.lastrowid)
        self.conn.commit()
        self.assertTrue(
            services.delete_payment(self.conn, payment_id)["deleted"])
        self.assertTrue(services.delete_expense(self.conn, expense_id)["ok"])


if __name__ == "__main__":
    unittest.main()
