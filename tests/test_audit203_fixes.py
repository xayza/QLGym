"""Vòng rà soát 203 — tiền/hóa đơn sâu lần mười bốn (70/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- A1 Mã HD từ 1.000.000 trở lên (7 chữ số, chữ số đầu khác 0) không
  được nhận diện: hóa đơn id 1000000 sinh mã HD1000000 nhưng
  _sepay_codes không trích được mã đó trong nội dung chuyển khoản
  (tiền về không ghi), _canonical_invoice_code chỉ đúng nhờ rơi về
  mã theo id (mã lưu khác id thì bị đổi), và _dedupe_invoice_codes
  khi mở lại DB coi HD1000000 là mã sai rồi sinh lại HD000002 —
  mã QR đã in không khớp nữa. Mã 7 số có số 0 dẫn đầu (HD0000012)
  vẫn bị chặn như cũ, không khớp nhầm HD000001.
- A2 Mã HD lưu bằng chữ số thập phân Unicode khác (Ả Rập/Devanagari)
  chèn lúc app đang chạy bị _canonical_invoice_code bỏ qua rồi rơi
  về mã theo id, trong khi migration mở DB (vòng 148) chuẩn hóa
  đúng mã đó: cùng một hóa đơn hai mã khác nhau trước/sau khi mở
  lại app, QR/biên nhận lệch mã đã in. Nay runtime đổi chữ số Nd
  về ASCII như migration/số tiền vòng 143. Nội dung SePay chữ số
  Ả Rập vẫn bị từ chối theo thiết kế chặt vòng 62/197.
- A3 Giao diện hiện mã hóa đơn nguyên văn biến thể (thường/nhóm
  gạch/chữ số Ả Rập) ở bảng hóa đơn, biên nhận, ô chọn hóa đơn và
  hồ sơ: invoiceCodeText chuẩn hóa như server (gồm mã 7+ số đầu
  khác 0), mã sai dạng rơi về HD theo id.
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


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit203.db"
        self.conn = init_db(self.db_path)
        self.conn.execute(
            "INSERT INTO members(id, code, full_name, phone)"
            " VALUES(1, 'HV0001', 'Member203', '0900203001')")
        self.conn.commit()

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def add_invoice(self, invoice_id, code, total=300000):
        self.conn.execute(
            "INSERT INTO invoices(id, member_id, total_vnd, code, status)"
            " VALUES(?, 1, ?, ?, 'unpaid')", (invoice_id, total, code))
        self.conn.commit()

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)
        return self.conn


class InvoiceCodeMillionTest(_Base):
    def test_canonical_seven_digit_nonzero_lead(self):
        self.assertEqual(
            services._canonical_invoice_code("HD1000000", 5), "HD1000000")
        self.assertEqual(
            services._canonical_invoice_code("hd-1-000-000", 5),
            "HD1000000")
        self.assertEqual(
            services._canonical_invoice_code("HD12345678", 5),
            "HD12345678")

    def test_canonical_seven_digit_zero_lead_still_fallback(self):
        self.assertEqual(
            services._canonical_invoice_code("HD0000012", 1), "HD000001")
        self.assertEqual(
            services._canonical_invoice_code("HD0123456", 9), "HD000009")

    def test_sepay_codes_seven_digit(self):
        self.assertEqual(
            services._sepay_codes("thanh toan HD1000000"), ["HD1000000"])
        self.assertEqual(
            services._sepay_codes("HD-1-000-000"), ["HD1000000"])
        self.assertEqual(services._sepay_codes("HD0000012"), [])
        self.assertEqual(services._sepay_codes("HD0123456"), [])

    def test_dedupe_keeps_million_code_on_reopen(self):
        self.add_invoice(1000000, "HD1000000")
        self.add_invoice(2, "HD000002")
        conn = self.reopen()
        rows = dict(conn.execute("SELECT id, code FROM invoices"))
        self.assertEqual(rows[1000000], "HD1000000")
        self.assertEqual(rows[2], "HD000002")

    def test_get_invoice_million_code_differs_from_id(self):
        self.add_invoice(5, "HD1000000")
        self.assertEqual(
            services.get_invoice(self.conn, 5)["code"], "HD1000000")

    def test_vietqr_url_carries_million_code(self):
        services.update_vietqr_settings(self.conn, {
            "bank_code": "MB", "account_number": "0901000099",
            "account_name": "TEST VIETQR"}, user_id=1)
        self.add_invoice(1000000, "HD1000000")
        invoice = services.get_invoice(self.conn, 1000000)
        url = services.vietqr_url(self.conn, invoice, 300000)
        self.assertIsNotNone(url)
        self.assertIn("addInfo=HD1000000", url)


class InvoiceCodeUnicodeDigitsTest(_Base):
    def test_canonical_arabic_and_devanagari_digits(self):
        self.assertEqual(
            services._canonical_invoice_code("HD٠٠٠٧٨١", 5), "HD000781")
        self.assertEqual(
            services._canonical_invoice_code("HD०००७८१", 5), "HD000781")
        self.assertEqual(
            services._canonical_invoice_code("HD١٠٠٠٠٠٠", 5), "HD1000000")

    def test_get_invoice_arabic_code_runtime(self):
        self.add_invoice(5, "HD٠٠٠٧٨٢")
        self.assertEqual(
            services.get_invoice(self.conn, 5)["code"], "HD000782")
        rows = services.list_invoices(self.conn, 1)
        self.assertEqual(rows[0]["code"], "HD000782")

    def test_list_payments_invoice_code_arabic(self):
        self.add_invoice(5, "HD٠٠٠٧٨٢")
        services.record_payment(
            self.conn,
            {"invoice_id": 5, "amount_vnd": 100000, "method": "cash"},
            received_by=1)
        payments = services.list_payments(self.conn)
        self.assertEqual(payments[0]["invoice_code"], "HD000782")

    def test_sepay_content_arabic_still_rejected(self):
        # Thiết kế chặt vòng 62/197: nội dung chuyển khoản chữ số
        # Ả Rập không tự khớp hóa đơn.
        self.assertEqual(services._sepay_codes("HD٠٠٠٠٠١"), [])


class MoneyGuardTest(_Base):
    def test_overdue_and_debt_unchanged(self):
        self.add_invoice(7, "HD000007")
        yesterday = (services.today() - timedelta(days=1)).isoformat()
        self.conn.execute(
            "UPDATE invoices SET due_date = ? WHERE id = 7",
            (yesterday,))
        self.conn.commit()
        rows = services.list_invoices(self.conn, 1)
        self.assertEqual(rows[0]["debt_vnd"], 300000)
        self.assertTrue(rows[0]["overdue"])


class ChainGuardTest(_Base):
    def _member_plan(self, price, months, **kw):
        member = services.create_member(self.conn, {
            "full_name": "Guard203", "phone": "0900203999"})
        plan = services.create_plan(self.conn, {
            "price_vnd": price, "duration_months": months, **kw})
        return member, plan

    def _pay_debt(self, member_id):
        invoice = services.list_invoices(self.conn, member_id)[0]
        if invoice["debt_vnd"]:
            services.record_payment(self.conn, {
                "invoice_id": invoice["id"],
                "amount_vnd": invoice["debt_vnd"], "method": "cash"},
                received_by=1)
        return invoice

    def test_change_chain_cancel_refunds_paid_minus_one_day(self):
        member, plan_a = self._member_plan(300000, 1)
        sub_a = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan_a["id"],
            "promotion_id": None})
        self._pay_debt(member["id"])
        plan_b = services.create_plan(self.conn, {
            "price_vnd": 600000, "duration_months": 2})
        sub_b = services.change_subscription(
            self.conn, sub_a["id"],
            {"plan_id": plan_b["id"], "promotion_id": None})
        self._pay_debt(member["id"])
        plan_c = services.create_plan(self.conn, {
            "price_vnd": 900000, "duration_months": 3})
        sub_c = services.change_subscription(
            self.conn, sub_b["id"],
            {"plan_id": plan_c["id"], "promotion_id": None})
        self._pay_debt(member["id"])
        result = services.cancel_subscription(
            self.conn, sub_c["id"], {"reason": "guard"})
        # Đã trả tổng 900k, hủy ngay ngày đầu gói C: hoàn 900k trừ
        # giá trị 1 ngày của gói C (làm tròn nửa lên như server).
        from datetime import date
        total_days = (date.fromisoformat(sub_c["end_date"])
                      - date.fromisoformat(sub_c["start_date"])).days + 1
        used_one_day = (2 * 900000 + total_days) // (2 * total_days)
        self.assertEqual(result["refund_vnd"], 900000 - used_one_day)
        for invoice in services.list_invoices(self.conn, member["id"]):
            self.assertEqual(invoice["debt_vnd"], 0)

    def test_cancel_queued_renewal_refunds_partial_only(self):
        member, plan = self._member_plan(300000, 1)
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})
        self._pay_debt(member["id"])
        renewal = services.renew_subscription(
            self.conn, sub["id"], {"promotion_id": None})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash"}, received_by=1)
        result = services.cancel_subscription(
            self.conn, renewal["id"], {"reason": "guard"})
        self.assertEqual(result["refund_vnd"], 100000)
        self.assertEqual(
            services.get_subscription(self.conn, sub["id"])["status"],
            "active")

    def test_sessions_change_credit_remaining_sessions(self):
        member, plan = self._member_plan(300000, 1, session_limit=10)
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})
        self.conn.execute(
            "UPDATE subscriptions SET sessions_used = 3 WHERE id = ?",
            (sub["id"],))
        self.conn.commit()
        self._pay_debt(member["id"])
        plan_b = services.create_plan(self.conn, {
            "price_vnd": 600000, "duration_months": 2})
        services.change_subscription(
            self.conn, sub["id"],
            {"plan_id": plan_b["id"], "promotion_id": None})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["credit_vnd"], 210000)
        self.assertEqual(invoice["debt_vnd"], 390000)


if __name__ == "__main__":
    unittest.main()
