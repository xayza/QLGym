"""Vòng rà soát 107 — VietQR/SePay sâu lần sáu.

DI1 envelope lỗi/list/phân trang biến thể vẫn ghi tiền hoặc mất trang hai;
DI2 giao dịch failed/tiền ra dạng bool/chữ biến thể vẫn ghi thu;
DI3 mã giao dịch placeholder dùng chung nuốt khoản thật, mã tham chiếu
biến thể không chống trùng; DI4 số tiền/giờ/mã HD biến thể không đọc;
DI5 cài đặt cũ chèn ký tự vô hình/toàn giác báo đã cấu hình mà không sinh
QR, mã SePay toàn giác không khớp webhook/poll; DI6 poll nén deflate
không giải được.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zlib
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
            self.conn, {"full_name": "QR Một Linh Bảy", "phone": "0900000107"})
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

    def _poll_body(self, body, urls=None, headers=None):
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
            if headers is not None:
                headers.append(req.headers)
            raw = body(req.full_url) if callable(body) else body
            return FakeResp(raw)

        with patch("app.services.urllib.request.urlopen", side_effect=fake):
            return services.check_sepay_payment(self.conn, self.invoice["id"])

    def _poll(self, items, **extra):
        return self._poll_body(json.dumps({"data": items, **extra}).encode())


class EnvelopeListPaginationTest(_Base):
    def test_poll_error_envelope_variants_not_recorded(self):
        item = {"id": "DI1-1", "content": self.code, "amount_in": 10000}
        for envelope in ({"isSuccess": False}, {"success": "off"},
                         {"error_message": "bad token"},
                         {"errorMessage": "bad token"},
                         {"result": "failed"}, {"state": "error"}):
            with self.subTest(envelope=envelope):
                with self.assertRaises(services.GymError):
                    self._poll_body(json.dumps(
                        {"data": [item], **envelope}).encode())
        self.assertEqual(self._payments(), [])

    def test_webhook_error_envelope_variants_not_recorded(self):
        for envelope in ({"isSuccess": False}, {"success": "no"},
                         {"error_message": "bad token"}):
            with self.subTest(envelope=envelope):
                res = self._webhook(
                    {"id": "DI1-2", "content": self.code,
                     "transferAmount": 10000, **envelope})
                self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])

    def test_poll_list_key_variants_record(self):
        for i, key in enumerate(("records", "transactionList",
                                 "transaction_list", "payments")):
            with self.subTest(key=key):
                item = {"id": f"DI1-L{i}", "content": self.code,
                        "amount_in": 10000}
                res = self._poll_body(json.dumps({key: [item]}).encode())
                self.assertEqual(res["amount"], 10000, res)
        item = {"id": "DI1-L9", "content": self.code, "amount_in": 10000}
        res = self._poll_body(json.dumps(
            {"data": {"records": [item]}}).encode())
        self.assertEqual(res["amount"], 10000, res)
        self.assertEqual(len(self._payments()), 5)

    def test_webhook_list_wrapper_variants_record(self):
        for i, key in enumerate(("records", "payload", "response")):
            with self.subTest(key=key):
                res = self._webhook({key: [
                    {"id": f"DI1-W{i}", "content": self.code,
                     "transferAmount": 10000}]})
                self.assertEqual(res.get("recorded"), 1, res)
        self.assertEqual(len(self._payments()), 3)

    def test_poll_pagination_metadata_variants_fetch_page2(self):
        page1 = [{"id": f"X{i}", "content": "HD999999", "amount_in": 1000}
                 for i in range(20)]
        for meta in ({"totalRecords": 21}, {"total_items": 21},
                     {"hasNextPage": True}, {"has_next_page": True}):
            with self.subTest(meta=meta):
                def body(url, meta=meta):
                    if "page=2" in url:
                        return json.dumps({"data": [
                            {"id": f"DI1-P{sorted(meta)[0]}",
                             "content": self.code,
                             "amount_in": 10000}]}).encode()
                    return json.dumps(
                        {"data": page1, "pagination": meta}).encode()

                urls = []
                res = self._poll_body(body, urls)
                self.assertEqual(res["amount"], 10000, res)
                self.assertTrue(any("page=2" in u for u in urls), urls)


class FailedOutgoingVariantsTest(_Base):
    def test_failed_bool_and_word_variants_not_recorded(self):
        variants = [
            {"status": False}, {"verify_result": False},
            {"success": False}, {"success": "off"}, {"success": "no"},
            {"status": "không thành công"}, {"status": "declined"},
            {"status": "unsuccessful"},
        ]
        res = self._webhook([
            {"id": f"DI2-{i}", "content": self.code,
             "transferAmount": 10000, **variant}
            for i, variant in enumerate(variants)])
        self.assertEqual(res["recorded"], 0, res)
        self.assertEqual(self._payments(), [])

    def test_outgoing_variants_not_recorded(self):
        variants = [
            {"direction": "chi ra"}, {"type": "DB"},
            {"amount_out": "１００００"},
            {"amountOut": "10.000đ"},
        ]
        for i, variant in enumerate(variants):
            with self.subTest(variant=variant):
                res = self._webhook(
                    {"id": f"DI2-O{i}", "content": self.code,
                     "transferAmount": 10000, **variant})
                self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])


class PlaceholderRefTest(_Base):
    def test_placeholder_refs_do_not_swallow_second_payment(self):
        for i, ref in enumerate(
                (0, "00000000-0000-0000-0000-000000000000", "null")):
            member = services.create_member(
                self.conn, {"full_name": f"Placeholder {i}",
                            "phone": f"090000020{i}"})
            services.create_subscription(
                self.conn, {"member_id": member["id"],
                            "plan_id": self.plan["id"]})
            code = services.list_invoices(self.conn, member["id"])[0]["code"]
            with self.subTest(ref=ref):
                res = self._webhook([
                    {"id": ref, "content": code, "transferAmount": 10000},
                    {"id": ref, "content": code, "transferAmount": 10000},
                ])
                self.assertEqual(res["recorded"], 2, res)
        self.assertEqual([p[1] for p in self._payments()], [10000] * 6)

    def test_reference_code_variant_dedupes(self):
        res = self._webhook({"reference_code": "DI3-R1",
                             "content": self.code, "transferAmount": 10000})
        self.assertTrue(res["ok"], res)
        # Cùng mã tham chiếu gửi lại với số tiền khác vẫn là khoản cũ.
        res = self._webhook({"reference_code": "DI3-R1",
                             "content": self.code, "transferAmount": 20000})
        self.assertTrue(res.get("duplicate"), res)
        self.assertEqual([p[1] for p in self._payments()], [10000])


class AmountDateCodeVariantsTest(_Base):
    def test_amount_variants_record(self):
        res = self._webhook({"id": "DI4-1", "content": self.code,
                             "amount_in": "１００００"})
        self.assertTrue(res["ok"], res)
        res = self._webhook({"id": "DI4-2", "content": self.code,
                             "transfer_amount": 10000})
        self.assertTrue(res["ok"], res)
        res = self._webhook({"id": "DI4-3", "content": self.code,
                             "transferAmount": "10.000đ"})
        self.assertTrue(res["ok"], res)
        self.assertEqual([p[1] for p in self._payments()], [10000] * 3)

    def test_date_variants_parse(self):
        self.assertEqual(services._sepay_tx_date("09-12-2026 09:00:00 PM"),
                         "2026-12-09 21:00:00")
        self.assertEqual(
            services._sepay_item_tx_date(
                {"date": "09-12-2026", "time": "21:00:00"}),
            "2026-12-09 21:00:00")
        self.assertEqual(
            services._sepay_item_tx_date(
                {"date": "2026-12-09", "time": "09:00 PM"}),
            "2026-12-09 21:00:00")

    def test_grouped_invoice_code_records(self):
        grouped = f"{self.code[:2]}-{self.code[2:5]}-{self.code[5:]}"
        res = self._webhook({"id": "DI4-4", "content": grouped,
                             "transferAmount": 10000})
        self.assertTrue(res["ok"], res)
        self.assertEqual([p[1] for p in self._payments()], [10000])


class LegacySettingsTest(_Base):
    def test_invisible_chars_in_settings_still_generate_qr(self):
        services.set_setting(self.conn, "vietqr_bank", "M\u200bB")
        services.set_setting(self.conn, "vietqr_account", "123\u200b456789")
        services.set_setting(self.conn, "vietqr_account_name",
                             "CLUB\u200b GYM")
        settings = services.get_vietqr_settings(self.conn)
        self.assertTrue(settings["configured"], settings)
        url = services.vietqr_url(self.conn, self.invoice, 10000)
        self.assertIsNotNone(url)
        self.assertIn("MB-123456789-", url)

    def test_fullwidth_stored_token_matches_webhook_and_poll(self):
        services.set_setting(self.conn, "vietqr_sepay_token",
                             "ｔｏｋ\u200b")
        res = self._webhook({"id": "DI5-1", "content": self.code,
                             "transferAmount": 10000})
        self.assertTrue(res["ok"], res)
        headers = []
        res = self._poll(
            [{"id": "DI5-2", "content": self.code, "amount_in": 10000}])
        self.assertEqual(res["amount"], 10000, res)
        self._poll_body(json.dumps({"data": []}).encode(), headers=headers)
        auth = headers[0].get("Authorization") or headers[0].get(
            "authorization")
        self.assertEqual(auth, "Bearer tok")


class DeflatePollTest(_Base):
    def test_poll_deflate_body_records(self):
        item = {"id": "DI6-1", "content": self.code, "amount_in": 10000}
        body = zlib.compress(json.dumps({"data": [item]}).encode())
        res = self._poll_body(body)
        self.assertEqual(res["amount"], 10000, res)
        self.assertEqual([p[1] for p in self._payments()], [10000])


if __name__ == "__main__":
    unittest.main()
