"""Vòng rà soát 128 — tiền/hóa đơn sâu lần bảy.

ED1 paid_vnd lệch sổ phiếu thu/hoàn chèn lúc app đang chạy làm công
    nợ/thu tiền/SePay sai, thu trùng hoặc chặn thu oan.
ED2 Hủy gói dựa paid_vnd lệch sổ nên hoàn tiền mặt chưa từng thu
    hoặc trừ nợ oan.
ED3 Số tiền/mã liên kết vô hình, khoảng trắng, thập phân .00 chèn
    lúc app đang chạy/mở lại DB thành 0/mất hóa đơn.
ED4 Phương thức tiền mặt/chuyển khoản tiếng Việt và biến thể ngân
    hàng bị từ chối/tách dòng báo cáo.
"""

from __future__ import annotations

import json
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
        self.db_path = Path(self.tmp.name) / "audit128.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        self.plan = services.create_plan(self.conn, {
            "price_vnd": 300000, "duration_months": 1})

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member_invoice(self):
        self.seq += 1
        member = services.create_member(self.conn, {
            "full_name": f"Member128 {self.seq}",
            "phone": f"09000128{self.seq:02d}",
        })
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": self.plan["id"],
            "promotion_id": None, "start_date": TODAY.isoformat()})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        return member, sub, invoice

    def raw(self, sql, params=()):
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(sql, params)
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")


class LedgerMismatchTest(_Base):
    def test_paid_derived_from_payments_minus_refunds(self):
        member, _sub, invoice = self.member_invoice()
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000},
            received_by=1)
        # Hoàn một phần đời cũ + paid_vnd bị thổi lên trả đủ: nợ thật
        # là 300k - (100k thu - 20k hoàn) = 220k, không phải 0.
        self.raw(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd,"
            " reason, created_by) VALUES (?, ?, 20000, 'r', 1)",
            (invoice["id"], member["id"]))
        self.raw(
            "UPDATE invoices SET paid_vnd = 300000, status = 'paid'"
            " WHERE id = ?", (invoice["id"],))

        for got in (services.get_invoice(self.conn, invoice["id"]),
                    services.list_invoices(self.conn, member["id"])[0]):
            self.assertEqual(got["paid_vnd"], 80000)
            self.assertEqual(got["status"], "partial")
        self.assertEqual(
            services.list_invoices(self.conn, member["id"])[0]["debt_vnd"],
            220000)
        self.assertEqual(
            services.get_member(self.conn, member["id"])["debt_vnd"], 220000)
        self.assertEqual(
            services.list_members(self.conn)[0]["debt_vnd"], 220000)
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["invoices"][0]["debt_vnd"], 220000)

        with self.assertRaises(services.GymError):
            services.record_payment(self.conn, {
                "invoice_id": invoice["id"], "amount_vnd": 220001},
                received_by=1)
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 220000},
            received_by=1)
        got = services.get_invoice(self.conn, invoice["id"])
        self.assertEqual((got["paid_vnd"], got["status"]), (300000, "paid"))

    def test_deflated_paid_does_not_collect_twice_or_sepay(self):
        member, _sub, invoice = self.member_invoice()
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 300000},
            received_by=1)
        self.raw(
            "UPDATE invoices SET paid_vnd = 0, status = 'unpaid'"
            " WHERE id = ?", (invoice["id"],))
        self.assertEqual(
            services.list_invoices(self.conn, member["id"])[0]["debt_vnd"], 0)
        with self.assertRaises(services.GymError):
            services.record_payment(self.conn, {
                "invoice_id": invoice["id"], "amount_vnd": 1000},
                received_by=1)

        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "123456789",
            "account_name": "CLUB GYM", "sepay_token": "tok128"})
        result = services.apply_sepay_webhook(self.conn, {
            "id": "ED1-1", "content": invoice["code"],
            "transferAmount": 50000}, "tok128")
        self.assertFalse(result["ok"], result)
        self.assertEqual(len(services.list_payments(self.conn)), 1)

    def test_future_payment_becomes_paid_without_stale_column(self):
        member, _sub, invoice = self.member_invoice()
        future = (datetime.now(timezone.utc) + timedelta(days=1)).strftime(
            "%Y-%m-%d %H:%M:%S")
        self.raw(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 300000, 'cash', ?)", (invoice["id"], future))
        self.raw(
            "UPDATE invoices SET paid_vnd = 300000, status = 'paid'"
            " WHERE id = ?", (invoice["id"],))
        got = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual((got["paid_vnd"], got["debt_vnd"]), (0, 300000))
        self.assertIsNone(got["last_paid_at"])


class CancelLedgerMismatchTest(_Base):
    def test_cancel_inflated_paid_refunds_no_phantom_cash(self):
        _member, sub, invoice = self.member_invoice()
        # Chưa thu đồng nào nhưng paid_vnd nói đã thu đủ: hủy gói chỉ
        # giảm nợ phần chưa dùng, không chi tiền mặt chưa từng thu.
        self.raw(
            "UPDATE invoices SET paid_vnd = 300000, status = 'paid'"
            " WHERE id = ?", (invoice["id"],))
        result = services.cancel_subscription(
            self.conn, sub["id"], {"reason": "x"}, 1)
        self.assertEqual(result["refund_vnd"], 0)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM refunds").fetchone()[0],
            0)

    def test_cancel_deflated_paid_refunds_real_cash(self):
        _member, sub, invoice = self.member_invoice()
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 300000},
            received_by=1)
        self.raw(
            "UPDATE invoices SET paid_vnd = 0, status = 'unpaid'"
            " WHERE id = ?", (invoice["id"],))
        result = services.cancel_subscription(
            self.conn, sub["id"], {"reason": "x"}, 1)
        self.assertGreater(result["refund_vnd"], 250000)
        refund = self.conn.execute(
            "SELECT amount_vnd FROM refunds").fetchone()
        self.assertEqual(refund[0], result["refund_vnd"])


class StoredNumberVariantTest(_Base):
    def test_invisible_space_decimal_money_and_ids(self):
        member, _sub, invoice = self.member_invoice()
        self.raw(
            "UPDATE invoices SET total_vnd = ?, discount_vnd = ?,"
            " paid_vnd = 0, status = 'unpaid' WHERE id = ?",
            ("300\u200b000", "50 000", invoice["id"]))
        self.raw(
            "INSERT INTO payments(invoice_id, amount_vnd, method, note)"
            " VALUES (?, ?, 'cash', '')",
            (f"{invoice['id']}\u200b", "100.000,00"))
        self.raw(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd,"
            " reason, created_by) VALUES (?, ?, ?, 'r', 1)",
            (f" {invoice['id']} ", member["id"], "20000.00"))

        got = services.list_invoices(self.conn, member["id"])[0]
        json.dumps(got)
        self.assertEqual(got["total_vnd"], 300000)
        self.assertEqual(got["discount_vnd"], 50000)
        self.assertEqual(got["paid_vnd"], 80000)
        self.assertEqual(got["debt_vnd"], 170000)
        payments = services.list_payments(self.conn)
        self.assertEqual(payments[0]["invoice_id"], invoice["id"])
        self.assertEqual(payments[0]["amount_vnd"], 100000)
        report = services.report_summary(self.conn)
        self.assertEqual(report["membership_revenue_vnd"], 100000)
        self.assertEqual(report["refunds_vnd"], 20000)

        # Mở lại DB: migration cũng không reset các số biến thể về 0.
        self.conn.close()
        self.conn = init_db(self.db_path)
        got = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(
            (got["total_vnd"], got["discount_vnd"], got["paid_vnd"],
             got["debt_vnd"]),
            (300000, 50000, 80000, 170000))


class MethodVariantTest(_Base):
    def test_vietnamese_and_bank_methods_canonical(self):
        member, _sub, invoice = self.member_invoice()
        for method in ("Tiền mặt", "chuyển khoản", "bank-transfer",
                       "VietQR"):
            with self.subTest(method=method):
                payment = services.record_payment(self.conn, {
                    "invoice_id": invoice["id"], "amount_vnd": 10000,
                    "method": method}, received_by=1)
                self.assertIn(payment["method"], {"cash", "transfer"})
        methods = [item["method"] for item in services.list_payments(self.conn)]
        self.assertEqual(methods.count("cash"), 1)
        self.assertEqual(methods.count("transfer"), 3)
        report = services.report_summary(self.conn)
        by_method = {row["method"]: row["total_vnd"]
                     for row in report["by_method"]}
        self.assertEqual(by_method, {"cash": 10000, "transfer": 30000})

        # Dữ liệu đời cũ lưu thẳng nhãn tiếng Việt cũng về hai dòng.
        self.raw(
            "INSERT INTO payments(invoice_id, amount_vnd, method)"
            " VALUES (?, 5000, 'Tiền mặt')", (invoice["id"],))
        self.raw(
            "INSERT INTO payments(invoice_id, amount_vnd, method)"
            " VALUES (?, 7000, 'Chuyển khoản')", (invoice["id"],))
        report = services.report_summary(self.conn)
        by_method = {row["method"]: row["total_vnd"]
                     for row in report["by_method"]}
        self.assertEqual(by_method, {"cash": 15000, "transfer": 37000})
        self.assertEqual(
            services.get_member(self.conn, member["id"])["debt_vnd"],
            300000 - 52000)


if __name__ == "__main__":
    unittest.main()
