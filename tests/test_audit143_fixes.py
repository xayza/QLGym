"""Vòng rà soát 143 — tiền/hóa đơn sâu lần tám.

ES1 Khóa payload thu tiền biến thể (invoiceId/amountVnd/paymentMethod)
    bị bỏ qua lặng lẽ: paymentMethod='transfer' vẫn ghi tiền mặt như
    sửa gói/gia hạn vòng 141.
ES2 Status hóa đơn 'canceled' (một chữ l) không được coi đã hủy cả
    runtime lẫn giao diện; status toàn giác/vô hình mở lại DB bị
    migration ghi đè thành unpaid, hóa đơn hủy sống lại thu tiếp được.
ES3 Hạn thu dạng tên tháng/kèm giờ thật runtime hiện nguyên văn và
    không báo quá hạn, trong khi migration đã chuẩn hóa cùng dạng.
ES4 Phương thức transfer_payment/cash_on_delivery bị từ chối/tách
    dòng báo cáo cả nhập mới, dữ liệu cũ runtime/migration, giao diện.
ES5 Số tiền đời cũ chữ số Ả Rập (٣٠٠٠٠٠) thành 0 cả runtime,
    migration và giao diện, hóa đơn mất công nợ như SĐT vòng 136.
ES6 Ghi chú thu tiền đo độ dài trước NFKC/gộp khoảng trắng: khoảng
    trắng thừa bị chặn oan, ligature nở qua trần vẫn lưu.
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


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit143.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def invoice(self, price=300000):
        self.seq += 1
        member = services.create_member(self.conn, {
            "full_name": f"Member143 {self.seq}",
            "phone": f"09000143{self.seq:02d}",
        })
        plan = services.create_plan(self.conn, {
            "price_vnd": price, "duration_months": self.seq})
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "start_date": day(0), "promotion_id": None})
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

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)


class PaymentPayloadVariantTest(_Base):
    def test_camel_case_and_payment_method_alias(self):
        _, _, invoice = self.invoice()
        payment = services.record_payment(self.conn, {
            "invoiceId": invoice["id"], "amountVnd": 100000,
            "paymentMethod": "transfer", "note": "cam"})
        self.assertEqual(payment["invoice_id"], invoice["id"])
        self.assertEqual(payment["amount_vnd"], 100000)
        self.assertEqual(payment["method"], "transfer")

    def test_method_variant_key_not_silently_cash(self):
        _, _, invoice = self.invoice()
        payment = services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "payment-method": "transfer"})
        self.assertEqual(payment["method"], "transfer")

    def test_canonical_key_wins_over_alias(self):
        _, _, invoice = self.invoice()
        payment = services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "invoiceId": 99999,
            "amount_vnd": 50000, "amountVnd": 100000,
            "method": "cash", "paymentMethod": "transfer"})
        self.assertEqual(payment["amount_vnd"], 50000)
        self.assertEqual(payment["method"], "cash")


class InvoiceStatusCanceledTest(_Base):
    def test_canceled_runtime_debt_zero_and_blocked(self):
        _, _, invoice = self.invoice()
        payment = services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash"})
        self.raw_update("invoices", invoice["id"], status="canceled")
        got = services.get_invoice(self.conn, invoice["id"])
        self.assertEqual(got["status"], "cancelled")
        self.assertEqual(services.invoice_debt(got), 0)
        listed = services.list_invoices(self.conn)[0]
        self.assertEqual(listed["status"], "cancelled")
        self.assertEqual(listed["debt_vnd"], 0)
        with self.assertRaises(services.GymError):
            services.record_payment(self.conn, {
                "invoice_id": invoice["id"], "amount_vnd": 1000,
                "method": "cash"})
        with self.assertRaises(services.GymError):
            services.delete_payment(self.conn, payment["id"])

    def test_fullwidth_and_canceled_survive_reopen(self):
        _, _, first = self.invoice()
        _, _, second = self.invoice()
        self.raw_update(
            "invoices", first["id"], status=" Ｃａｎｃｅｌｌｅｄ\u200b ")
        self.raw_update("invoices", second["id"], status="canceled")
        self.reopen()
        raw = dict(self.conn.execute(
            "SELECT id, status FROM invoices").fetchall())
        self.assertEqual(raw[first["id"]], "cancelled")
        self.assertEqual(raw[second["id"]], "cancelled")
        for invoice in (first, second):
            got = services.get_invoice(self.conn, invoice["id"])
            self.assertEqual(got["status"], "cancelled")
            self.assertEqual(services.invoice_debt(got), 0)


class InvoiceDueDateVariantTest(_Base):
    def test_month_name_and_datetime_due_date_overdue(self):
        _, _, first = self.invoice()
        _, _, second = self.invoice()
        past = TODAY - timedelta(days=1)
        self.raw_update(
            "invoices", first["id"],
            due_date=past.strftime("%d %b %Y"))
        self.raw_update(
            "invoices", second["id"], due_date=day(-2) + " 10:00:00")
        listed = {row["id"]: row
                  for row in services.list_invoices(self.conn)}
        self.assertEqual(listed[first["id"]]["due_date"], day(-1))
        self.assertTrue(listed[first["id"]]["overdue"])
        self.assertEqual(listed[second["id"]]["due_date"], day(-2))
        self.assertTrue(listed[second["id"]]["overdue"])

    def test_garbage_time_tail_not_overdue(self):
        _, _, invoice = self.invoice()
        self.raw_update(
            "invoices", invoice["id"], due_date=day(-1) + " 25:99:99")
        listed = services.list_invoices(self.conn)[0]
        self.assertFalse(listed["overdue"])


class PaymentMethodVariantTest(_Base):
    def test_separator_method_variants_recorded(self):
        _, _, first = self.invoice()
        _, _, second = self.invoice()
        paid1 = services.record_payment(self.conn, {
            "invoice_id": first["id"], "amount_vnd": 100000,
            "method": "transfer_payment"})
        paid2 = services.record_payment(self.conn, {
            "invoice_id": second["id"], "amount_vnd": 100000,
            "method": "cash-on-delivery"})
        self.assertEqual(paid1["method"], "transfer")
        self.assertEqual(paid2["method"], "cash")

    def test_legacy_method_variant_runtime_and_migration(self):
        _, _, invoice = self.invoice()
        payment = services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash"})
        self.raw_update(
            "payments", payment["id"], method="payment-transfer")
        listed = services.list_payments(self.conn)[0]
        self.assertEqual(listed["method"], "transfer")
        self.reopen()
        raw = self.conn.execute(
            "SELECT method FROM payments WHERE id = ?",
            (payment["id"],)).fetchone()[0]
        self.assertEqual(raw, "transfer")


class ArabicDigitMoneyTest(_Base):
    def test_arabic_digit_total_and_payment_runtime(self):
        _, _, invoice = self.invoice()
        payment = services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash"})
        # ٣٠٠٠٠٠ = 300000, ١٠٠٠٠٠ = 100000
        self.raw_update(
            "invoices", invoice["id"], total_vnd="٣٠٠٠٠٠")
        self.raw_update(
            "payments", payment["id"], amount_vnd="١٠٠٠٠٠")
        got = services.get_invoice(self.conn, invoice["id"])
        self.assertEqual(got["total_vnd"], 300000)
        self.assertEqual(got["paid_vnd"], 100000)
        self.assertEqual(services.invoice_debt(got), 200000)
        listed_payment = services.list_payments(self.conn)[0]
        self.assertEqual(listed_payment["amount_vnd"], 100000)

    def test_arabic_digit_money_survives_reopen(self):
        _, _, invoice = self.invoice()
        payment = services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash"})
        self.raw_update(
            "invoices", invoice["id"], total_vnd="٣٠٠٠٠٠")
        self.raw_update(
            "payments", payment["id"], amount_vnd="١٠٠٠٠٠")
        self.reopen()
        raw_invoice = self.conn.execute(
            "SELECT total_vnd, paid_vnd, status FROM invoices"
            " WHERE id = ?", (invoice["id"],)).fetchone()
        self.assertEqual(tuple(raw_invoice), (300000, 100000, "partial"))
        raw_payment = self.conn.execute(
            "SELECT amount_vnd FROM payments WHERE id = ?",
            (payment["id"],)).fetchone()[0]
        self.assertEqual(raw_payment, 100000)


class PaymentNoteLengthTest(_Base):
    def test_note_length_measured_after_collapsing_spaces(self):
        _, _, invoice = self.invoice()
        payment = services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash", "note": "A" + " " * 2000 + "B"})
        self.assertEqual(payment["note"], "A B")

    def test_ligature_note_expanding_over_limit_rejected(self):
        _, _, invoice = self.invoice()
        with self.assertRaises(services.GymError):
            services.record_payment(self.conn, {
                "invoice_id": invoice["id"], "amount_vnd": 100000,
                "method": "cash", "note": "ﬀ" * 600})


if __name__ == "__main__":
    unittest.main()
