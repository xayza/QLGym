"""Vòng rà soát 137 — VietQR/SePay sâu lần tám.

EM1 envelope/giao dịch báo lỗi biến thể vẫn ghi tiền;
EM2 nhãn tiền ra + khóa số tiền vào/ra biến thể không nhận diện;
EM3 khóa mã giao dịch/nội dung/giờ biến thể + mã placeholder unknown;
EM4 poll danh sách/phân trang biến thể + phản hồi danh sách trần;
EM5 khóa payload cài đặt VietQR biến thể bị bỏ qua lặng lẽ.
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
            self.conn, {"full_name": "QR Một Ba Bảy", "phone": "0900000137"})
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


class EnvelopeItemErrorTest(_Base):
    def test_webhook_envelope_error_variants_not_recorded(self):
        variants = [
            {"error_code": "AUTH_401"},
            {"status_code": 401},
            {"http_status": 403},
            {"is_error": True},
            {"has_error": "true"},
            {"code": "401_UNAUTHORIZED"},
        ]
        for i, extra in enumerate(variants):
            with self.subTest(extra=extra):
                res = self._webhook({
                    "id": f"EM1-E{i}", "content": self.code,
                    "transferAmount": 10000, **extra})
                self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])

    def test_poll_envelope_error_variants_raise(self):
        for extra in ({"error_code": "AUTH_401"}, {"status_code": 401},
                      {"is_error": True}):
            with self.subTest(extra=extra):
                with self.assertRaises(services.GymError):
                    self._poll([{"id": "EM1-P", "content": self.code,
                                 "amount_in": 10000}], **extra)
        self.assertEqual(self._payments(), [])

    def test_item_failed_variants_not_recorded(self):
        variants = [
            {"status": "timeout"},
            {"status": "unpaid"},
            {"status": "waiting"},
            {"status": 401},
            {"error_message": "Invalid token"},
            {"error": "bank rejected"},
        ]
        for i, extra in enumerate(variants):
            with self.subTest(extra=extra):
                res = self._webhook({
                    "id": f"EM1-F{i}", "content": self.code,
                    "transferAmount": 10000, **extra})
                self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])


class OutgoingAmountAliasTest(_Base):
    def test_outgoing_variants_not_recorded(self):
        variants = [
            {"transferType": "payout"},
            {"transferType": "cash_out"},
            {"direction": "transfer_out"},
            {"type": "payment_sent"},
            {"debit_amount": 10000, "transferAmount": 10000},
            {"out_amount": 10000, "transferAmount": 10000},
            {"withdraw_amount": 10000, "amount": 10000},
        ]
        for i, extra in enumerate(variants):
            with self.subTest(extra=extra):
                res = self._webhook({
                    "id": f"EM2-O{i}", "content": self.code,
                    "transferAmount": 10000, **extra})
                self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])

    def test_amount_aliases_record(self):
        keys = ("credit_amount", "paid_amount", "payment_amount",
                "received_amount", "money_in")
        for i, key in enumerate(keys):
            with self.subTest(key=key):
                res = self._webhook({
                    "id": f"EM2-A{i}", "content": self.code, key: 10000})
                self.assertTrue(res["ok"], res)
        self.assertEqual(len(self._payments()), len(keys))


class RefCodeDateAliasTest(_Base):
    def test_ref_aliases_dedupe(self):
        for i, key in enumerate(("bank_transaction_id", "sepay_id",
                                 "reference_no", "txn_ref")):
            with self.subTest(key=key):
                ref = f"EM3-R{i}"
                res = self._webhook({key: ref, "content": self.code,
                                     "transferAmount": 10000})
                self.assertTrue(res["ok"], res)
                res = self._webhook({"id": ref, "content": self.code,
                                     "transferAmount": 10000})
                self.assertTrue(res.get("duplicate"), res)
        self.assertEqual(len(self._payments()), 4)

    def test_placeholder_ref_does_not_swallow_second(self):
        for amount in (10000, 11000):
            res = self._webhook({"id": "unknown", "content": self.code,
                                 "transferAmount": amount})
            self.assertTrue(res["ok"], res)
            self.assertFalse(res.get("duplicate"), res)
        self.assertEqual(len(self._payments()), 2)

    def test_code_field_aliases_record(self):
        keys = ("transfer_description", "payment_description",
                "transaction_description", "bank_description")
        for i, key in enumerate(keys):
            with self.subTest(key=key):
                res = self._webhook({"id": f"EM3-C{i}", key: self.code,
                                     "transferAmount": 10000})
                self.assertTrue(res["ok"], res)
        self.assertEqual(len(self._payments()), len(keys))

    def test_date_alias_and_formats_dedupe(self):
        for key in ("transaction_datetime", "transfer_datetime",
                    "payment_datetime", "tx_date"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._sepay_item_tx_date(
                        {key: "2026-12-09 21:00:00"}),
                    "2026-12-09 21:00:00")
        for raw in ("09 Dec 2026 21:00:00",
                    "2026-12-09 21:00:00 ICT",
                    "Wed, 09 Dec 2026 21:00:00 +0700"):
            with self.subTest(raw=raw):
                self.assertEqual(services._sepay_tx_date(raw),
                                 "2026-12-09 21:00:00")
        res = self._webhook({"content": self.code, "transferAmount": 10000,
                             "transaction_datetime": "09 Dec 2026 21:00:00"})
        self.assertTrue(res["ok"], res)
        res = self._webhook({"content": self.code, "transferAmount": 10000,
                             "transaction_date": "2026-12-09 21:00:00"})
        self.assertTrue(res.get("duplicate"), res)
        self.assertEqual(len(self._payments()), 1)


class PollListPaginationTest(_Base):
    def test_poll_top_level_and_list_key_variants(self):
        item = {"id": "EM4-T1", "content": self.code, "amount_in": 10000}
        res = self._poll_body(json.dumps([item]).encode())
        self.assertEqual(res["amount"], 10000, res)
        for i, key in enumerate(("entries", "bank_transactions",
                                 "transfers", "history")):
            with self.subTest(key=key):
                body = {key: [{"id": f"EM4-L{i}", "content": self.code,
                               "amount_in": 10000}]}
                res = self._poll_body(json.dumps(body).encode())
                self.assertEqual(res["amount"], 10000, res)
        self.assertEqual(len(self._payments()), 5)

    def test_poll_pagination_variants_fetch_page_two(self):
        scenarios = [
            {"has_next": "y"},
            {"page_count": 2},
            {"next_page_url": "https://userapi.sepay.vn/v2/transactions?page=2"},
        ]
        for i, meta in enumerate(scenarios):
            with self.subTest(meta=meta):
                urls = []

                def body(url, i=i, meta=meta):
                    if "&page=2" in url:
                        return json.dumps({"data": [{
                            "id": f"EM4-P{i}B", "content": self.code,
                            "amount_in": 10000}]}).encode()
                    return json.dumps({"data": [{
                        "id": f"EM4-P{i}A", "content": self.code,
                        "amount_in": 10000}], **meta}).encode()

                res = self._poll_body(body, urls=urls)
                self.assertEqual(res["amount"], 20000, res)
                self.assertEqual(len(urls), 2, urls)
        self.assertEqual(len(self._payments()), 6)


class SettingsPayloadAliasTest(_Base):
    def test_update_settings_key_variants(self):
        saved = services.update_vietqr_settings(self.conn, {
            "bank_code": "VCB",
            "account_number": "987654321",
            "accountName": "GYM MOI",
            "sepayToken": "tok2",
        })
        self.assertEqual(saved["bank"], "VCB")
        self.assertEqual(saved["account"], "987654321")
        self.assertEqual(saved["account_name"], "GYM MOI")
        res = self._webhook({"id": "EM5-1", "content": self.code,
                             "transferAmount": 10000}, token="tok2")
        self.assertTrue(res["ok"], res)


if __name__ == "__main__":
    unittest.main()
