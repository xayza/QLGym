"""Vòng rà soát 227 — VietQR/SePay sâu lần mười sáu.

A Trạng thái/hướng ghép tiền tố (payment_failed, thanh toán thất bại,
   outgoing_transfer, chuyển tiền ra...) vẫn ghi thu.
B Mã giao dịch khác hoa thường/dấu ngăn (FT123ABC/ft123abc, FT-123/
   FT123) ghi tiền hai lần.
C Webhook tiền về mã HD không tồn tại/không mã/hai mã không để nhật
   ký sepay_unmatched, tiền mất dấu vết.
D Mã HD ngăn bởi ^/`/$/?/!/•/gạch Unicode, chèn dấu tổ hợp, viết HĐ
   không khớp hóa đơn.
E amount_in="0 đồng"/"(0)" bị transferAmount che ghi thu khoản ra;
   tiền "300.000 đồng" không đọc được.
F Poll trang 2 trả lại nguyên trang 1 (máy chủ bỏ qua &page=2) ghi
   tiền hai lần khoản trần.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        self.plan = services.create_plan(
            self.conn, {"name": "1 tháng", "price_vnd": 600000,
                        "duration_months": 1})
        self.member = services.create_member(
            self.conn, {"full_name": "QR Hai Hai Bảy",
                        "phone": "0900000227"})
        services.create_subscription(
            self.conn, {"member_id": self.member["id"],
                        "plan_id": self.plan["id"]})
        self.invoice = services.list_invoices(
            self.conn, self.member["id"])[0]
        self.code = self.invoice["code"]
        services.update_vietqr_settings(
            self.conn,
            {"bank": "MB", "account": "123456789",
             "account_name": "CLUB GYM", "sepay_token": "tok"})

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _tx(self, amount=300000, ref="227001",
            date="2026-12-09 21:00:00", **extra):
        tx = {"id": ref, "transferAmount": amount, "content": self.code,
              "transaction_date": date}
        tx.update(extra)
        return tx

    def _payments(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT invoice_id, amount_vnd, note FROM payments ORDER BY id")]

    def _unmatched(self):
        return [r[0] for r in self.conn.execute(
            "SELECT detail FROM audit_logs"
            " WHERE action = 'sepay_unmatched' ORDER BY id")]

    def _webhook(self, payload, token="tok"):
        return services.apply_sepay_webhook(self.conn, payload, token)

    def _poll(self, payload, urls=None):
        class FakeResp:
            def __init__(self, raw):
                self.raw = raw

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return self.raw if n < 0 else self.raw[:n]

        def fake(req, timeout=None):
            url = req.full_url
            if urls is not None:
                urls.append(url)
            body = payload(url) if callable(payload) else payload
            return FakeResp(json.dumps(body).encode())

        with patch("app.services.urllib.request.urlopen",
                   side_effect=fake):
            return services.check_sepay_payment(
                self.conn, self.invoice["id"])


class TestStatusDirectionCompounds(_Base):
    def test_failed_status_prefix_compounds_not_recorded(self):
        for status in ("payment_failed", "transaction_failed",
                       "payment_pending", "transfer_cancelled",
                       "payment_refunded", "order_expired",
                       "thanh toán thất bại", "giao dịch bị hủy",
                       "thanh toán đang chờ xác nhận"):
            with self.subTest(status=status):
                res = self._webhook(self._tx(status=status))
                self.assertFalse(res["ok"], res)
                self.assertEqual(self._payments(), [])

    def test_outgoing_direction_compounds_not_recorded(self):
        for extra in ({"transfer_type": "outgoing_transfer"},
                      {"transfer_type": "chuyển tiền ra"},
                      {"direction": "money_outgoing"},
                      {"type": "debit_transaction"},
                      {"direction": "transfer_outgoing"}):
            with self.subTest(extra=extra):
                res = self._webhook(self._tx(**extra))
                self.assertFalse(res["ok"], res)
                self.assertEqual(self._payments(), [])

    def test_success_compounds_still_recorded(self):
        for i, extra in enumerate((
                {"status": "payment_success"},
                {"status": "transfer_completed"},
                {"transfer_type": "incoming_transfer"},
                {"transfer_type": "chuyển tiền vào"},
                {"direction": "credit_transaction"})):
            with self.subTest(extra=extra):
                res = self._webhook(self._tx(
                    amount=100000, ref=f"22710{i}", **extra))
                self.assertTrue(res["ok"], res)
        self.assertEqual(len(self._payments()), 5)


class TestRefCanonical(_Base):
    def test_ref_case_and_separators_duplicate(self):
        for first, second in (("FT123ABC", "ft123abc"),
                              ("FT 123", "FT123"),
                              ("FT-123", "FT123"),
                              ("FT.123", "ft123")):
            with self.subTest(first=first, second=second):
                self.conn.execute("DELETE FROM payments")
                self.conn.commit()
                self.assertTrue(self._webhook(
                    self._tx(ref=first))["ok"])
                res = self._webhook(self._tx(ref=second))
                self.assertTrue(res.get("duplicate"), res)
                self.assertEqual(len(self._payments()), 1)

    def test_distinct_refs_still_recorded(self):
        self.assertTrue(self._webhook(self._tx(ref="FT-123"))["ok"])
        self.assertTrue(self._webhook(self._tx(ref="FT-124"))["ok"])
        self.assertEqual(len(self._payments()), 2)


class TestUnmatchedTrace(_Base):
    def test_unknown_code_leaves_unmatched_audit(self):
        tx = self._tx(content="HD999999")
        res = self._webhook(tx)
        self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])
        audits = self._unmatched()
        self.assertEqual(len(audits), 1, audits)
        self.assertIn("HD999999", audits[0])
        self.assertIn("300.000", audits[0])
        # Gửi lại cùng giao dịch không spam thêm dòng.
        self._webhook(tx)
        self.assertEqual(len(self._unmatched()), 1)

    def test_no_code_and_two_codes_leave_unmatched_audit(self):
        res = self._webhook(self._tx(ref="227201",
                                     content="chuyen tien tap gym"))
        self.assertFalse(res["ok"], res)
        res = self._webhook(self._tx(
            ref="227202", content=f"{self.code} HD999999"))
        self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])
        self.assertEqual(len(self._unmatched()), 2)

    def test_batch_bare_unknown_counts_each(self):
        bare = {"transferAmount": 300000, "content": "HD999999"}
        res = self._webhook([dict(bare), dict(bare)])
        self.assertEqual(res["failed"], 2, res)
        self.assertEqual(len(self._unmatched()), 2)

    def test_poll_two_codes_leaves_unmatched_audit(self):
        payload = {"data": [{"id": "227203", "transferAmount": 300000,
                             "content": f"{self.code} HD999999",
                             "transaction_date": "2026-12-09 21:00:00"}]}
        res = self._poll(payload)
        self.assertFalse(res["paid"], res)
        self.assertEqual(self._payments(), [])
        self.assertEqual(len(self._unmatched()), 1)

    def test_outgoing_unknown_no_audit(self):
        res = self._webhook(self._tx(content="HD999999",
                                     transfer_type="out"))
        self.assertFalse(res["ok"], res)
        self.assertEqual(self._unmatched(), [])


class TestHdCodeSeparators(_Base):
    def test_remaining_separators_and_combining(self):
        for content in ("HD^000001", "HD`000001", "HD$000001",
                        "HD?000001", "HD!000001", "HD•000001",
                        "HD−000001", "HD‐000001", "H́D000001",
                        "HD́000001", "HĐ000001"):
            with self.subTest(content=content):
                self.assertEqual(
                    services._sepay_codes(content), ["HD000001"])

    def test_webhook_bullet_separator_records(self):
        res = self._webhook(self._tx(content="HD•000001"))
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(self._payments()), 1)


class TestAmountZeroText(_Base):
    def test_amount_in_zero_text_blocks_transfer_amount(self):
        for amount_in in ("0 đồng", "(0)", "0,00 đồng", "-0 đồng"):
            with self.subTest(amount_in=amount_in):
                res = self._webhook(self._tx(
                    amount_in=amount_in, transferAmount=300000))
                self.assertFalse(res["ok"], res)
                self.assertEqual(self._payments(), [])

    def test_amount_dong_suffix_records(self):
        self.assertEqual(
            services._sepay_amount_value("300.000 đồng"), 300000)
        res = self._webhook(self._tx(amount="300.000 đồng"))
        self.assertTrue(res["ok"], res)
        self.assertEqual(self._payments()[0][1], 300000)


class TestPollRepeatedPage(_Base):
    def test_repeated_page_bare_not_double_recorded(self):
        urls = []

        def payload(url):
            return {"data": [{"transferAmount": 300000,
                              "content": self.code}], "total": 2}

        res = self._poll(payload, urls)
        self.assertTrue(any("&page=2" in url for url in urls), urls)
        self.assertEqual(res["amount"], 300000, res)
        self.assertEqual(len(self._payments()), 1)

    def test_different_second_page_still_recorded(self):
        def payload(url):
            if "&page=2" in url:
                return {"data": [{"transferAmount": 200000,
                                  "content": self.code}], "total": 2}
            return {"data": [{"transferAmount": 300000,
                              "content": self.code}], "total": 2}

        res = self._poll(payload)
        self.assertEqual(res["amount"], 500000, res)
        self.assertEqual(len(self._payments()), 2)

    def test_day_ticket_qr_snapshot_price(self):
        services.update_day_ticket_price(self.conn, {"price_vnd": 50000})
        ticket = services.sell_day_ticket(
            self.conn, {"full_name": "Vé Ngày", "phone": "0900000228",
                        "method": "transfer", "paid": False})
        services.update_day_ticket_price(self.conn, {"price_vnd": 80000})
        invoice = services.get_invoice(self.conn, ticket["invoice_id"])
        url = services.vietqr_url(self.conn, invoice, 80000)
        self.assertIn("amount=50000", url)
        self.assertIn(invoice["code"], url)


if __name__ == "__main__":
    unittest.main()
