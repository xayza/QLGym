"""Vong ra soat 173 - tien/hoa don sau lan muoi mot.

F1 QR khong tao lai khi nhan mot phan bang thu tay o quay khac trong
    luc khung QR dang mo: poll SePay tra paid:false (khong co tien
    SePay moi) nhung debt_vnd da giam, ma QR cu van mang so no ban
    dau, khach quet lai chuyen thua.
F2 get_invoice tra last_paid_at theo gio UTC trong khi list_invoices
    (cung hoa don, cung khoan thu) tra gio dia phuong: thanh toan
    17:30 UTC 10/12 thi bien nhan/huong dan lay tu get_invoice hien
    ngay 10/12, con bang hoa don hien dung 00:30 11/12 gio VN.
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
from app.services import GymError

TODAY = services.today()


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit173.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def invoice(self, price=300000, start_off=0):
        self.seq += 1
        member = services.create_member(self.conn, {
            "full_name": f"Member173 {self.seq}",
            "phone": f"09000173{self.seq:02d}",
        })
        plan = services.create_plan(self.conn, {
            "price_vnd": price, "duration_months": self.seq})
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "start_date": day(start_off), "promotion_id": None})
        rows = services.list_invoices(self.conn, member["id"])
        self.assertEqual(len(rows), 1)
        return member, sub, rows[0]

    def raw_update(self, table, row_id, **fields):
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        assignments = ", ".join(f"{name} = ?" for name in fields)
        self.conn.execute(
            f"UPDATE {table} SET {assignments} WHERE id = ?",
            (*fields.values(), row_id))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")

    def vietnamese_day(self, offset: int) -> str:
        target = TODAY + timedelta(days=offset)
        return (f"{target.day:02d} tháng {target.month:02d} "
                f"năm {target.year}")


class GetInvoiceLastPaidLocalTest(_Base):
    def test_last_paid_at_is_local_like_list(self):
        _, _, invoice = self.invoice()
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 100000, 'cash', '2026-12-10 17:30:00')",
            (invoice["id"],))
        self.conn.commit()
        got = services.get_invoice(self.conn, invoice["id"])
        listed = [item for item in services.list_invoices(self.conn)
                  if item["id"] == invoice["id"]][0]
        expected = services._to_local_text("2026-12-10 17:30:00")
        self.assertEqual(got["last_paid_at"], expected)
        self.assertEqual(got["last_paid_at"], listed["last_paid_at"])

    def test_last_paid_at_date_only_payment_is_local_midnight(self):
        _, _, invoice = self.invoice()
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 100000, 'cash', '2026-12-10')",
            (invoice["id"],))
        self.conn.commit()
        got = services.get_invoice(self.conn, invoice["id"])
        listed = [item for item in services.list_invoices(self.conn)
                  if item["id"] == invoice["id"]][0]
        self.assertEqual(
            got["last_paid_at"],
            services._to_local_text("2026-12-10"))
        self.assertEqual(got["last_paid_at"], listed["last_paid_at"])

    def test_last_paid_at_none_when_unpaid(self):
        _, _, invoice = self.invoice()
        got = services.get_invoice(self.conn, invoice["id"])
        self.assertIsNone(got["last_paid_at"])


class VietqrClampAfterPartialTest(_Base):
    def setUp(self):
        super().setUp()
        services.update_vietqr_settings(self.conn, {
            "bank_code": "MB", "account_number": "0901000099",
            "account_name": "TEST VIETQR"}, user_id=1)

    def test_qr_clamps_to_remaining_debt_after_partial(self):
        _, _, invoice = self.invoice()
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash"})
        fresh = services.get_invoice(self.conn, invoice["id"])
        self.assertEqual(services.invoice_debt(fresh), 200000)
        url = services.vietqr_url(self.conn, fresh, 300000)
        self.assertIsNotNone(url)
        self.assertIn("amount=200000", url)
        self.assertIn("HD", url)

    def test_qr_none_for_cancelled_invoice(self):
        _, _, invoice = self.invoice()
        self.raw_update("invoices", invoice["id"], status="canceled")
        fresh = services.get_invoice(self.conn, invoice["id"])
        self.assertEqual(fresh["status"], "cancelled")
        self.assertIsNone(services.vietqr_url(self.conn, fresh, 100000))


class RecordPaymentAmountGuardTest(_Base):
    def test_grouped_and_arabic_amount_rejected_clearly(self):
        for value in ("300.000", "300,000", "٣٠٠٠٠٠", "３０００００",
                      "100000.00", "100000.5"):
            _, _, invoice = self.invoice()
            with self.assertRaises(GymError, msg=repr(value)):
                services.record_payment(self.conn, {
                    "invoice_id": invoice["id"], "amount_vnd": value,
                    "method": "cash"})
            # Khong ghi nham khoan nao: cong no giu nguyen.
            self.assertEqual(
                services.invoice_debt(
                    services.get_invoice(self.conn, invoice["id"])),
                300000)

    def test_zero_and_over_debt_rejected(self):
        _, _, invoice = self.invoice()
        for value in (0, -5, 300001):
            with self.assertRaises(GymError):
                services.record_payment(self.conn, {
                    "invoice_id": invoice["id"], "amount_vnd": value,
                    "method": "cash"})

    def test_partial_then_rest_pays_in_full(self):
        _, _, invoice = self.invoice()
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash"})
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 200000,
            "method": "transfer"})
        got = services.get_invoice(self.conn, invoice["id"])
        self.assertEqual(got["status"], "paid")
        self.assertEqual(services.invoice_debt(got), 0)


class DueDateAndOverdueTest(_Base):
    def test_due_is_max_created_plus_7_and_start(self):
        _, _, invoice_today = self.invoice(start_off=0)
        self.assertEqual(invoice_today["due_date"], day(7))
        _, _, invoice_future = self.invoice(start_off=30)
        self.assertEqual(invoice_future["due_date"], day(30))

    def test_overdue_with_vietnamese_due_date(self):
        _, _, invoice = self.invoice()
        self.raw_update(
            "invoices", invoice["id"],
            due_date=self.vietnamese_day(-2))
        row = [item for item in services.list_invoices(self.conn)
               if item["id"] == invoice["id"]][0]
        self.assertEqual(row["due_date"], day(-2))
        self.assertTrue(row["overdue"])

    def test_not_overdue_on_due_day(self):
        _, _, invoice = self.invoice()
        self.raw_update("invoices", invoice["id"], due_date=day(0))
        row = [item for item in services.list_invoices(self.conn)
               if item["id"] == invoice["id"]][0]
        self.assertFalse(row["overdue"])


class DeletePaymentGuardTest(_Base):
    def test_delete_payment_of_cancelled_invoice_blocked(self):
        _, _, invoice = self.invoice()
        payment = services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash"})
        self.raw_update("invoices", invoice["id"], status="cancelled")
        with self.assertRaises(GymError):
            services.delete_payment(self.conn, payment["id"], user_id=1)

    def test_delete_payment_with_refund_blocked(self):
        _, _, invoice = self.invoice()
        payment = services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash"})
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd,"
            " reason) VALUES (?, ?, 50000, 'test')",
            (invoice["id"], invoice["member_id"]))
        self.conn.commit()
        with self.assertRaises(GymError):
            services.delete_payment(self.conn, payment["id"], user_id=1)

    def test_delete_payment_restores_debt(self):
        _, _, invoice = self.invoice()
        payment = services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash"})
        services.delete_payment(self.conn, payment["id"], user_id=1)
        got = services.get_invoice(self.conn, invoice["id"])
        self.assertEqual(got["status"], "unpaid")
        self.assertEqual(services.invoice_debt(got), 300000)


class CancelRefundTest(_Base):
    def test_cancel_after_full_pay_refunds_unused_and_no_double(self):
        _, sub, invoice = self.invoice()
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 300000,
            "method": "cash"})
        result = services.cancel_subscription(
            self.conn, sub["id"], {"reason": "test"}, user_id=1)
        self.assertGreater(result.get("refund_vnd", 0), 0)
        got = services.get_invoice(self.conn, invoice["id"])
        self.assertEqual(got["status"], "cancelled")
        self.assertEqual(services.invoice_debt(got), 0)
        with self.assertRaises(GymError):
            services.cancel_subscription(
                self.conn, sub["id"], {"reason": "again"}, user_id=1)
        got2 = services.get_invoice(self.conn, invoice["id"])
        self.assertEqual(got2["paid_vnd"], got["paid_vnd"])


if __name__ == "__main__":
    unittest.main()
