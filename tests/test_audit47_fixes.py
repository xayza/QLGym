"""Vòng rà soát 47 — VietQR/SePay sâu.

AQ1 cùng giao dịch qua poll (reference_number) và webhook (id/referenceCode)
ghi trùng; AQ2 mã HD nằm ở trường content/description/code phụ bị bỏ qua,
số tiền webhook ở amount_in/amount dự phòng bị che; AQ3 QR cho hóa đơn
hủy/đã trả đủ và số tiền QR vượt công nợ; AQ4 giờ epoch/overflow, số tiền
nhóm nghìn kèm phần thập phân, mã HD ngăn bằng / hoặc :; AQ5 envelope
SePay báo lỗi dạng chuỗi vẫn ghi tiền, data lồng danh sách không đọc được.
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
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        self.member = services.create_member(self.conn, {"full_name": "QR Bốn Bảy", "phone": "0900004701"})
        services.create_subscription(self.conn, {"member_id": self.member["id"], "plan_id": plan["id"]})
        self.invoice = services.list_invoices(self.conn, self.member["id"])[0]
        services.update_vietqr_settings(
            self.conn,
            {"bank": "MB", "account": "123456789", "account_name": "CLUB GYM", "sepay_token": "tok"},
        )

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _poll_raw(self, payload):
        body = json.dumps(payload).encode()

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return body

        with patch("app.services.urllib.request.urlopen", return_value=FakeResp()):
            return services.check_sepay_payment(self.conn, self.invoice["id"])

    def _poll(self, items):
        return self._poll_raw({"data": items})

    def _payments(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT amount_vnd, note FROM payments ORDER BY id").fetchall()]


class CrossChannelDedupTest(_Base):
    def test_poll_then_webhook_same_transaction_not_double(self):
        # Poll ghi theo reference_number, webhook cùng giao dịch mang id
        # SePay + referenceCode là mã ngân hàng: vẫn là 1 khoản 100k.
        self._poll([{
            "id": 9001, "amount_in": 100000,
            "transaction_content": self.invoice["code"], "reference_number": "BANKREF1",
        }])
        res = services.apply_sepay_webhook(
            self.conn,
            {"id": 9001, "referenceCode": "BANKREF1", "content": self.invoice["code"],
             "transferAmount": 100000, "transferType": "in"},
            "tok",
        )
        self.assertTrue(res.get("duplicate"), res)
        self.assertEqual([p[0] for p in self._payments()], [100000])

    def test_webhook_then_poll_same_transaction_not_double(self):
        services.apply_sepay_webhook(
            self.conn,
            {"id": 9002, "referenceCode": "BANKREF2", "content": self.invoice["code"],
             "transferAmount": 100000, "transferType": "in"},
            "tok",
        )
        res = self._poll([{
            "id": 9002, "amount_in": 100000,
            "transaction_content": self.invoice["code"], "reference_number": "BANKREF2",
        }])
        self.assertEqual(res["amount"], 0)
        self.assertEqual([p[0] for p in self._payments()], [100000])


class ContentFieldsTest(_Base):
    def test_webhook_code_in_description_and_code_field(self):
        res = services.apply_sepay_webhook(
            self.conn,
            {"id": "W1", "content": "chuyen tien", "description": f"TT {self.invoice['code']}",
             "transferAmount": 100000, "transferType": "in"},
            "tok",
        )
        self.assertTrue(res["ok"], res)
        res = services.apply_sepay_webhook(
            self.conn,
            {"id": "W2", "content": "chuyen tien", "code": self.invoice["code"],
             "transferAmount": 100000, "transferType": "in"},
            "tok",
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual([p[0] for p in self._payments()], [100000, 100000])

    def test_poll_code_in_secondary_field(self):
        res = self._poll([{
            "amount_in": 100000, "transaction_content": "chuyen tien",
            "code": self.invoice["code"], "reference_number": "P47",
        }])
        self.assertTrue(res["paid"], res)
        self.assertEqual([p[0] for p in self._payments()], [100000])

    def test_two_codes_across_fields_rejected(self):
        other = "HD999999" if self.invoice["code"] != "HD999999" else "HD888888"
        res = services.apply_sepay_webhook(
            self.conn,
            {"id": "W3", "content": self.invoice["code"], "description": other,
             "transferAmount": 100000, "transferType": "in"},
            "tok",
        )
        self.assertFalse(res["ok"])
        self.assertEqual(self._payments(), [])

    def test_webhook_amount_fallback_fields(self):
        res = services.apply_sepay_webhook(
            self.conn,
            {"id": "W4", "content": self.invoice["code"], "transferAmount": 0,
             "amount_in": 100000, "transferType": "in"},
            "tok",
        )
        self.assertTrue(res["ok"], res)
        res = services.apply_sepay_webhook(
            self.conn,
            {"id": "W5", "content": self.invoice["code"], "transferAmount": 0,
             "amount": 50000, "transferType": "in"},
            "tok",
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual([p[0] for p in self._payments()], [100000, 50000])


class VietqrUrlTest(_Base):
    def test_amount_clamped_to_debt(self):
        url = services.vietqr_url(self.conn, self.invoice, 999999)
        self.assertIn("amount=300000", url)

    def test_no_qr_for_paid_invoice(self):
        services.record_payment(self.conn, {"invoice_id": self.invoice["id"], "amount_vnd": 300000, "method": "cash"})
        fresh = services.get_invoice(self.conn, self.invoice["id"])
        self.assertIsNone(services.vietqr_url(self.conn, fresh, 100000))

    def test_no_qr_for_cancelled_invoice(self):
        self.conn.execute("UPDATE invoices SET status = 'cancelled' WHERE id = ?", (self.invoice["id"],))
        self.conn.commit()
        fresh = services.get_invoice(self.conn, self.invoice["id"])
        self.assertIsNone(services.vietqr_url(self.conn, fresh, 100000))


class ParseEdgeTest(_Base):
    def test_tx_date_overflow_and_epoch(self):
        self.assertEqual(services._sepay_tx_date("9999-12-31T23:00:00+00:00"), "")
        self.assertEqual(services._sepay_tx_date("0001-01-01T00:30:00+07:00"), "")
        # Epoch giây UTC -> giờ VN.
        self.assertEqual(services._sepay_tx_date(1767225600), "2026-01-01 07:00:00")
        self.assertEqual(services._sepay_tx_date(1767225600000), "2026-01-01 07:00:00")
        self.assertEqual(services._sepay_tx_date(True), "")

    def test_amount_grouped_with_decimal_tail(self):
        self.assertEqual(services._sepay_amount_value("300.000,00"), 300000)
        self.assertEqual(services._sepay_amount_value("300,000.00"), 300000)
        self.assertEqual(services._sepay_amount_value("300.000"), 300000)

    def test_code_separator_slash_colon(self):
        code = self.invoice["code"]
        res = services.apply_sepay_webhook(
            self.conn,
            {"id": "S1", "content": f"TT HD/{code[2:]}", "transferAmount": 100000, "transferType": "in"},
            "tok",
        )
        self.assertTrue(res["ok"], res)


class EnvelopeTest(_Base):
    def test_success_string_false_rejected(self):
        with self.assertRaises(services.GymError):
            self._poll_raw({"success": "false", "data": [{
                "amount_in": 100000, "transaction_content": self.invoice["code"],
                "reference_number": "E47",
            }]})
        self.assertEqual(self._payments(), [])

    def test_status_error_rejected(self):
        with self.assertRaises(services.GymError):
            self._poll_raw({"status": "error", "data": [{
                "amount_in": 100000, "transaction_content": self.invoice["code"],
                "reference_number": "E48",
            }]})
        self.assertEqual(self._payments(), [])

    def test_nested_data_list_read(self):
        res = self._poll_raw({"success": True, "data": {"transactions": [{
            "amount_in": 100000, "transaction_content": self.invoice["code"],
            "reference_number": "E49",
        }]}})
        self.assertTrue(res["paid"], res)
        self.assertEqual([p[0] for p in self._payments()], [100000])


if __name__ == "__main__":
    unittest.main()
