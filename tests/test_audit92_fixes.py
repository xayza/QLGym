"""Vòng rà soát 92 — VietQR/SePay sâu lần năm.

CT1 giao dịch failed/pending/cancelled trong lô/poll vẫn ghi tiền, tiền ra
ghi "tiền ra"/toàn giác không nhận diện; CT2 payload lồng/chuỗi JSON/BOM/
UTF-16 và trường mã/giờ/mã giao dịch biến thể không đọc; CT3 poll chỉ lấy
trang đầu, tiền ở trang hai mất hút; CT4 cài đặt cũ toàn giác/nhóm số bằng
dấu chấm, tên tài khoản quá dài, mã SePay thừa khoảng trắng; CT5 poll gặp
mã giao dịch đã ghi cho hóa đơn khác vẫn báo đã nhận một phần, hai khoản
không mã vào hóa đơn hủy trong cùng lô chỉ một nhật ký hoàn tiền.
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
    price = 300000

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        self.plan = services.create_plan(
            self.conn, {"name": "1 tháng", "price_vnd": self.price,
                        "duration_months": 1})
        self.member = services.create_member(
            self.conn, {"full_name": "QR Chín Hai", "phone": "0900009201"})
        services.create_subscription(
            self.conn, {"member_id": self.member["id"], "plan_id": self.plan["id"]})
        self.invoice = services.list_invoices(self.conn, self.member["id"])[0]
        self.code = self.invoice["code"]
        services.update_vietqr_settings(
            self.conn,
            {"bank": "MB", "account": "123456789", "account_name": "CLUB GYM",
             "sepay_token": "tok"},
        )

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _payments(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT invoice_id, amount_vnd, note FROM payments ORDER BY id")]

    def _webhook(self, payload, token="tok"):
        return services.apply_sepay_webhook(self.conn, payload, token)

    def _poll_body(self, body, urls=None):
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
            if urls is not None:
                urls.append(req.full_url)
            raw = body(req.full_url) if callable(body) else body
            return FakeResp(raw)

        with patch("app.services.urllib.request.urlopen", side_effect=fake):
            return services.check_sepay_payment(self.conn, self.invoice["id"])

    def _poll(self, items, **extra):
        return self._poll_body(json.dumps({"data": items, **extra}).encode())


class ItemStatusTest(_Base):
    def test_batch_failed_pending_cancelled_not_recorded(self):
        res = self._webhook([
            {"id": "CT1-1", "content": self.code, "transferAmount": 10000,
             "status": "failed"},
            {"id": "CT1-2", "content": self.code, "transferAmount": 10000,
             "transaction_status": "pending"},
            {"id": "CT1-3", "content": self.code, "transferAmount": 10000,
             "state": "cancelled"},
            {"id": "CT1-4", "content": self.code, "transferAmount": 10000,
             "status": "reversed"},
        ])
        self.assertEqual(res["recorded"], 0, res)
        self.assertEqual(self._payments(), [])

    def test_poll_failed_item_not_recorded_but_success_is(self):
        res = self._poll([
            {"id": "CT1-5", "content": self.code, "amount_in": 10000,
             "status": "failed"},
            {"id": "CT1-6", "content": self.code, "amount_in": 20000,
             "status": "success"},
        ])
        self.assertEqual(res["amount"], 20000, res)
        self.assertEqual([p[1] for p in self._payments()], [20000])

    def test_outgoing_accented_and_fullwidth_not_recorded(self):
        for i, kind in enumerate(["tiền ra", "chuyển ra", "rút tiền", "ｏｕｔ"]):
            with self.subTest(kind=kind):
                res = self._webhook(
                    {"id": f"CT1-O{i}", "content": self.code,
                     "transferAmount": 10000, "transferType": kind})
                self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])


class PayloadVariantsTest(_Base):
    def test_nested_code_with_top_amount_records(self):
        res = self._webhook({"transferAmount": 10000,
                             "transaction": {"id": "CT2-1", "content": self.code}})
        self.assertTrue(res["ok"], res)
        self.assertEqual([p[1] for p in self._payments()], [10000])

    def test_variant_fields_record_with_ref_note(self):
        res = self._webhook({"uuid": "CT2-U1", "payment_code": self.code,
                             "transferAmount": 10000,
                             "transfer_date": "2026/12/09 21:00:00"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(self._payments()[0][2], "SePay #CT2-U1")

    def test_micro_epoch_and_slash_date_parse(self):
        self.assertTrue(services._sepay_tx_date(1765290000000000))
        self.assertEqual(services._sepay_tx_date("2026/12/09 21:00:00"),
                         "2026-12-09 21:00:00")

    def test_webhook_string_payloads_record(self):
        res = self._webhook(json.dumps(
            {"id": "CT2-2", "content": self.code, "transferAmount": 10000}))
        self.assertTrue(res["ok"], res)
        res = self._webhook({"data": json.dumps(
            [{"id": "CT2-3", "content": self.code, "transferAmount": 10000}])})
        self.assertEqual(res["recorded"], 1, res)
        self.assertEqual([p[1] for p in self._payments()], [10000, 10000])

    def test_poll_bom_utf16_double_encoded_record(self):
        item = {"id": "CT2-4", "content": self.code, "amount_in": 10000}
        bodies = [
            b"\xef\xbb\xbf" + json.dumps({"data": [item]}).encode(),
            json.dumps({"data": [dict(item, id="CT2-5")]}).encode("utf-16"),
            json.dumps(json.dumps(
                {"data": [dict(item, id="CT2-6")]})).encode(),
            json.dumps({"data": json.dumps(
                [dict(item, id="CT2-7")])}).encode(),
        ]
        for body in bodies:
            with self.subTest(body=body[:20]):
                res = self._poll_body(body)
                self.assertEqual(res["amount"], 10000, res)
        self.assertEqual([p[1] for p in self._payments()], [10000] * 4)


class PollPaginationTest(_Base):
    def test_poll_fetches_second_page(self):
        page1 = [{"id": f"X{i}", "content": "HD999999", "amount_in": 1000}
                 for i in range(20)]

        def body(url):
            if "page=2" in url:
                return json.dumps({"data": [
                    {"id": "CT3-1", "content": self.code,
                     "amount_in": 50000}]}).encode()
            return json.dumps({
                "data": page1,
                "pagination": {"total": 21, "per_page": 20,
                               "current_page": 1, "total_pages": 2},
            }).encode()

        urls = []
        res = self._poll_body(body, urls)
        self.assertEqual(res["amount"], 50000, res)
        self.assertTrue(any("page=2" in u for u in urls), urls)
        self.assertEqual([p[1] for p in self._payments()], [50000])


class LegacySettingsTest(_Base):
    def test_fullwidth_and_grouped_account_normalized(self):
        services.set_setting(self.conn, "vietqr_bank", "ＭＢ")
        services.set_setting(self.conn, "vietqr_account", "１２３４.５６７８")
        settings = services.get_vietqr_settings(self.conn)
        self.assertTrue(settings["configured"], settings)
        url = services.vietqr_url(self.conn, self.invoice, 10000)
        self.assertIn("MB-12345678-", url)

    def test_overlong_account_name_not_configured(self):
        services.set_setting(self.conn, "vietqr_account_name", "A" * 500)
        self.assertFalse(services.get_vietqr_settings(self.conn)["configured"])
        self.assertIsNone(services.vietqr_url(self.conn, self.invoice, 10000))

    def test_stored_token_surrounding_spaces_webhook_ok(self):
        services.set_setting(self.conn, "vietqr_sepay_token", " tok ")
        res = self._webhook({"id": "CT4-1", "content": self.code,
                             "transferAmount": 10000})
        self.assertTrue(res["ok"], res)


class MisleadingStatusTest(_Base):
    def test_poll_ref_recorded_for_other_invoice_not_paid(self):
        other_member = services.create_member(
            self.conn, {"full_name": "Người Khác", "phone": "0900009202"})
        services.create_subscription(
            self.conn, {"member_id": other_member["id"],
                        "plan_id": self.plan["id"]})
        other = services.list_invoices(self.conn, other_member["id"])[0]
        self._webhook({"id": "CT5-1", "content": other["code"],
                       "transferAmount": 300000})
        res = self._poll([{"id": "CT5-1", "content": self.code,
                           "amount_in": 300000}])
        self.assertFalse(res["paid"], res)
        self.assertEqual(res["debt_vnd"], 300000, res)

    def test_batch_two_bare_cancelled_two_unmatched_audits(self):
        self.conn.execute("UPDATE invoices SET status='cancelled' WHERE id=?",
                          (self.invoice["id"],))
        self.conn.commit()
        payload = {"content": self.code, "transferAmount": 50000}
        self._webhook([dict(payload), dict(payload)])
        count = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action='sepay_unmatched'"
        ).fetchone()[0]
        self.assertEqual(count, 2)
        # Gửi lại cùng lô không spam thêm nhật ký.
        self._webhook([dict(payload), dict(payload)])
        count = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action='sepay_unmatched'"
        ).fetchone()[0]
        self.assertEqual(count, 2)


if __name__ == "__main__":
    unittest.main()
