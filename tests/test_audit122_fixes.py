"""Vòng rà soát 122 — VietQR/SePay sâu lần bảy.

DX1 mã hóa đơn/ghi chú chống trùng biến thể chèn lúc app đang chạy làm
QR sai nội dung, webhook không tìm thấy hóa đơn, ghi tiền hai lần;
DX2 khóa payload/envelope/danh sách/phân trang biến thể không nhận diện;
DX3 nhãn failed/tiền ra tiếng Việt/Anh biến thể vẫn ghi thu;
DX4 mã giao dịch/số tiền/giờ biến thể không chống trùng/không ghi;
DX5 poll raw deflate + envelope message lỗi + links.next dạng object.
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
            self.conn, {"full_name": "QR Một Hai Hai", "phone": "0900000122"})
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


class RuntimeInvoiceCodeNoteTest(_Base):
    def test_invoice_code_variant_qr_webhook_poll(self):
        for variant in ("ｈｄ０００００１", "hd-000-001",
                        "HD\u200b000001".encode()):
            with self.subTest(variant=variant):
                self.conn.execute(
                    "UPDATE invoices SET code = ? WHERE id = ?",
                    (variant, self.invoice["id"]))
                self.conn.commit()
                got = services.get_invoice(self.conn, self.invoice["id"])
                self.assertEqual(got["code"], self.code)
                url = services.vietqr_url(self.conn, got, 10000)
                self.assertIn(f"addInfo={self.code}", url)
        res = self._webhook({"id": "DX1-1", "content": self.code,
                             "transferAmount": 10000})
        self.assertTrue(res["ok"], res)
        res = self._poll([{"id": "DX1-2", "content": self.code,
                           "amount_in": 10000}])
        self.assertEqual(res["amount"], 10000, res)
        self.assertEqual(len(self._payments()), 2)

    def test_payment_note_variant_dedupes(self):
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, note)"
            " VALUES (?, ?, 'transfer', ?)",
            (self.invoice["id"], 10000, "ＳｅＰａｙ #DX1-N1"))
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, note)"
            " VALUES (?, ?, 'transfer', ?)",
            (str(self.invoice["id"]), "１０.０００", "sepay"))
        self.conn.commit()
        res = self._webhook({"id": "DX1-N1", "content": self.code,
                             "transferAmount": 10000})
        self.assertTrue(res.get("duplicate"), res)
        # Khoản không mã/không giờ: tổng đã ghi biến thể vẫn phải tính,
        # gửi lại cùng khoản không ghi lần hai.
        res = self._webhook({"content": self.code, "transferAmount": 10000})
        self.assertTrue(res.get("duplicate"), res)
        self.assertEqual(len(self._payments()), 2)

    def test_manual_payment_sepay_note_variant_blocked(self):
        for note in ("ｓｅｐａｙ #X", "SePay\u200b #X", "sepay"):
            with self.subTest(note=note):
                with self.assertRaises(services.GymError):
                    services.record_payment(
                        self.conn,
                        {"invoice_id": self.invoice["id"],
                         "amount_vnd": 10000, "method": "transfer",
                         "note": note},
                        received_by=1)
        self.assertEqual(self._payments(), [])


class PayloadKeyVariantTest(_Base):
    def test_webhook_key_variants_record(self):
        variants = [
            {"Id": "DX2-1", "Content": self.code, "TransferAmount": 10000},
            {"ｉｄ": "DX2-2", "ｃｏｎｔｅｎｔ": self.code,
             "ｔｒａｎｓｆｅｒ＿ａｍｏｕｎｔ": 10000},
            {"reference-number": "DX2-3", "transfer.content": self.code,
             "amount in": 10000},
        ]
        for payload in variants:
            with self.subTest(payload=payload):
                res = self._webhook(payload)
                self.assertTrue(res["ok"], res)
        self.assertEqual(len(self._payments()), 3)

    def test_poll_envelope_and_list_key_variants(self):
        item = {"id": "DX2-E1", "content": self.code, "amount_in": 10000}
        with self.assertRaises(services.GymError):
            self._poll_body(json.dumps(
                {"ｄａｔａ": [item], "ｓｕｃｃｅｓｓ": False}).encode())
        self.assertEqual(self._payments(), [])
        res = self._poll_body(json.dumps({"content": [item]}).encode())
        self.assertEqual(res["amount"], 10000, res)

    def test_poll_pagination_variant_fetches_page2(self):
        page1 = [{"id": f"X{i}", "content": "HD999999", "amount_in": 1000}
                 for i in range(20)]
        for meta in ({"has_next": 1}, {"ｈａｓ＿ｎｅｘｔ": True}):
            with self.subTest(meta=meta):
                def body(url, meta=meta):
                    if "page=2" in url:
                        return json.dumps({"data": [
                            {"id": f"DX2-P{len(self._payments())}",
                             "content": self.code,
                             "amount_in": 10000}]}).encode()
                    return json.dumps(
                        {"data": page1, "pagination": meta}).encode()

                urls = []
                res = self._poll_body(body, urls)
                self.assertEqual(res["amount"], 10000, res)
                self.assertTrue(any("page=2" in u for u in urls), urls)


class FailedOutgoingLabelTest(_Base):
    def test_failed_label_variants_not_recorded(self):
        labels = ["đã hoàn tiền", "đang chờ", "chờ xử lý", "bị từ chối",
                  "in progress", "chargeback", "awaiting confirmation"]
        res = self._webhook([
            {"id": f"DX3-F{i}", "content": self.code,
             "transferAmount": 10000, "status": label}
            for i, label in enumerate(labels)])
        self.assertEqual(res["recorded"], 0, res)
        self.assertEqual(self._payments(), [])

    def test_outgoing_label_variants_not_recorded(self):
        labels = ["tiền đi", "chuyển đi", "ghi nợ", "outward",
                  "payment out"]
        for i, label in enumerate(labels):
            with self.subTest(label=label):
                res = self._webhook(
                    {"id": f"DX3-O{i}", "content": self.code,
                     "transferAmount": 10000, "direction": label})
                self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])


class RefAmountDateVariantTest(_Base):
    def test_ref_variants_dedupe_against_plain(self):
        res = self._webhook({"id": 123, "content": self.code,
                             "transferAmount": 10000})
        self.assertTrue(res["ok"], res)
        for ref in ("１２３", "123.0", "+123"):
            with self.subTest(ref=ref):
                res = self._webhook({"id": ref, "content": self.code,
                                     "transferAmount": 10000})
                self.assertTrue(res.get("duplicate"), res)
        self.assertEqual(len(self._payments()), 1)

    def test_amount_currency_prefix_records(self):
        for i, amount in enumerate(("VND 10000", "₫10000", "vnđ10.000")):
            with self.subTest(amount=amount):
                res = self._webhook({"id": f"DX4-A{i}", "content": self.code,
                                     "transferAmount": amount})
                self.assertTrue(res["ok"], res)
        self.assertEqual([p[1] for p in self._payments()], [10000] * 3)

    def test_date_variants_parse(self):
        for raw in ("09.12.2026 21:00:00", "20261209 21:00:00",
                    "20261209210000", "9/12/2026 21:00:00",
                    "2026-12-9 21:00:00"):
            with self.subTest(raw=raw):
                self.assertEqual(services._sepay_tx_date(raw),
                                 "2026-12-09 21:00:00")


class PollEncodingEnvelopeTest(_Base):
    def test_poll_raw_deflate_records(self):
        item = {"id": "DX5-1", "content": self.code, "amount_in": 10000}
        compressor = zlib.compressobj(wbits=-15)
        body = compressor.compress(
            json.dumps({"data": [item]}).encode()) + compressor.flush()
        res = self._poll_body(body)
        self.assertEqual(res["amount"], 10000, res)

    def test_poll_message_error_envelope_not_recorded(self):
        item = {"id": "DX5-2", "content": self.code, "amount_in": 10000}
        with self.assertRaises(services.GymError):
            self._poll_body(json.dumps(
                {"data": [item], "message": "Invalid token"}).encode())
        self.assertEqual(self._payments(), [])

    def test_poll_links_next_object_fetches_page2(self):
        page1 = [{"id": f"X{i}", "content": "HD999999", "amount_in": 1000}
                 for i in range(20)]

        def body(url):
            if "page=2" in url:
                return json.dumps({"data": [
                    {"id": "DX5-P2", "content": self.code,
                     "amount_in": 10000}]}).encode()
            return json.dumps(
                {"data": page1,
                 "links": {"next": {"href": "https://example.invalid/?page=2"}}}
            ).encode()

        urls = []
        res = self._poll_body(body, urls)
        self.assertEqual(res["amount"], 10000, res)
        self.assertTrue(any("page=2" in u for u in urls), urls)


if __name__ == "__main__":
    unittest.main()
