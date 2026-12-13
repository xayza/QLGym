"""Vòng rà soát 197 — VietQR/SePay sâu lần mười bốn.

A1 Tiền vào phụ = 0 tường minh (credit_amount/paid_amount/...) vẫn lấy
   transferAmount ghi thu oan khoản ra; số tiền chèn ký tự vô hình,
   thập phân .0/,0, dấu trừ Unicode, đuôi đ. bị coi rác.
A2 Mã HD ngăn bởi +/#/=|/ngoặc hoặc H D tách chữ không khớp; khóa
   payload gạch chéo/hai chấm (transfer/amount) bị bỏ qua lặng lẽ.
A3 Giờ chuyển múi tên châu Á/châu Âu (WIB/SGT/JST/CET...) và ngày
   thứ tự (9th Dec) trả rỗng, mất khóa chống trùng.
A4 Trạng thái cancel/returned/bounced/incomplete/settlement_failed/
   hoàn trả và hướng DBIT/debit_transfer/rút/D vẫn ghi thu.
A5 Envelope lỗi lồng data.data.data/payload, message Token expired/
   Invalid signature, code âm vẫn ghi tiền; token thân webhook lồng
   sâu/Authorization Bearer không được nhận.
A6 Phân trang meta/pagination bọc JSON chuỗi và con trỏ trong
   links.next dạng dict không đi theo; total "20.0" đọc thành 200.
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
    price = 600000

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        self.plan = services.create_plan(
            self.conn, {"name": "1 tháng", "price_vnd": self.price,
                        "duration_months": 1})
        self.member = services.create_member(
            self.conn, {"full_name": "QR Một Chín Bảy",
                        "phone": "0900000197"})
        self.subscription = services.create_subscription(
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

    def _tx(self, amount=300000, ref="197001",
            date="2026-12-09 21:00:00", **extra):
        tx = {"id": ref, "transferAmount": amount, "content": self.code,
              "transaction_date": date}
        tx.update(extra)
        return tx

    def _payments(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT invoice_id, amount_vnd, note FROM payments ORDER BY id")]

    def _poll_json(self, payload, urls=None):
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

    def _webhook(self, payload, token="tok"):
        return services.apply_sepay_webhook(self.conn, payload, token)


class TestAmountZeroAndParse(_Base):
    def test_alt_credit_zero_blocks_transfer_amount(self):
        for key in ("credit_amount", "creditAmount", "paid_amount",
                    "received_amount", "money_in"):
            with self.subTest(key=key):
                self.assertEqual(services._sepay_item_amount(
                    {key: 0, "transferAmount": 300000}), 0)
                self.assertEqual(services._webhook_amount(
                    {key: "0", "transferAmount": 300000}), 0)

    def test_alt_credit_zero_webhook_not_recorded(self):
        res = self._webhook(self._tx(credit_amount=0))
        self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])

    def test_amount_in_wins_over_alt_zero(self):
        self.assertEqual(services._sepay_item_amount(
            {"amount_in": 300000, "credit_amount": 0}), 300000)

    def test_amount_parse_variants(self):
        for raw, want in [("300\u200b000", 300000),
                          ("300000đ.", 300000),
                          ("300000.0", 300000),
                          ("300000,0", 300000),
                          ("300.000,0", 300000),
                          ("\u2212300000", -300000)]:
            with self.subTest(raw=raw):
                self.assertEqual(
                    services._sepay_amount_value(raw), want)
        self.assertEqual(services._sepay_amount_value("300000.5"), 0)


class TestCodesAndKeys(_Base):
    def test_code_separators(self):
        digits = self.code[2:]
        for text in (f"H D {digits}", f"HD+{digits}", f"HD#{digits}",
                     f"HD={digits}", f"HD({digits})", f"HD|{digits}",
                     f"HD # {digits}"):
            with self.subTest(text=text):
                self.assertEqual(services._sepay_codes(text), [self.code])

    def test_code_seven_digit_guard(self):
        self.assertEqual(services._sepay_codes("HD#0000012"), [])

    def test_code_separator_webhook_recorded(self):
        tx = self._tx()
        tx["content"] = f"HD#{self.code[2:]}"
        res = self._webhook(tx)
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(self._payments()), 1)

    def test_slash_colon_keys(self):
        self.assertEqual(services._sepay_item_amount(
            {"transfer/amount": 300000}), 300000)
        self.assertEqual(services._sepay_item_codes(
            {"transaction:content": self.code}), {self.code})
        self.assertEqual(services._sepay_item_amount(
            {"amount/in": 0, "transferAmount": 300000}), 0)


class TestTxDateZonesOrdinal(_Base):
    def test_asia_europe_zones(self):
        for raw in ("2026-12-09 21:00:00 WIB",
                    "2026-12-09 22:00:00 WITA",
                    "2026-12-09 23:00:00 WIT",
                    "2026-12-09 22:00:00 SGT",
                    "2026-12-09 22:00:00 HKT",
                    "2026-12-09 23:00:00 JST",
                    "2026-12-09 23:00:00 KST",
                    "2026-12-09 15:00:00 CET",
                    "2026-12-09 16:00:00 CEST",
                    "2026-12-09 16:00:00 EET",
                    "2026-12-09 17:00:00 EEST",
                    "09 Dec 2026 15:00:00 CET"):
            with self.subTest(raw=raw):
                self.assertEqual(services._sepay_tx_date(raw),
                                 "2026-12-09 21:00:00")

    def test_ordinal_day(self):
        self.assertEqual(services._sepay_tx_date(
            "9th Dec 2026 21:00:00"), "2026-12-09 21:00:00")
        self.assertEqual(services._sepay_tx_date(
            "Dec 9th, 2026 9:00 PM"), "2026-12-09 21:00:00")
        self.assertEqual(services._sepay_tx_date(
            "1st Jan 2027 00:30:00"), "2027-01-01 00:30:00")

    def test_zone_date_dedupes_with_plain(self):
        tx = self._tx()
        del tx["id"]
        tx["transaction_date"] = "2026-12-09 22:00:00 SGT"
        self.assertTrue(self._webhook(tx)["ok"])
        tx2 = self._tx()
        del tx2["id"]
        res = self._webhook(tx2)
        self.assertTrue(res.get("duplicate"), res)
        self.assertEqual(len(self._payments()), 1)


class TestFailedOutgoing(_Base):
    def test_failed_status_variants(self):
        for status in ("cancel", "returned", "bounced", "incomplete",
                       "settlement_failed", "failure", "errored",
                       "hoàn trả", "chưa hoàn thành"):
            with self.subTest(status=status):
                self.assertTrue(services._sepay_item_failed(
                    {"status": status}))

    def test_failed_webhook_not_recorded(self):
        res = self._webhook(self._tx(status="returned"))
        self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])

    def test_outgoing_variants(self):
        for direction in ("DBIT", "debit_transfer", "rút", "D"):
            with self.subTest(direction=direction):
                self.assertTrue(services._sepay_is_outgoing(
                    {"direction": direction}))
        self.assertFalse(services._sepay_is_outgoing(
            {"direction": "CRDT"}))
        self.assertFalse(services._sepay_is_outgoing(
            {"direction": "C"}))

    def test_outgoing_webhook_not_recorded(self):
        res = self._webhook(self._tx(direction="DBIT"))
        self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])


class TestEnvelopeAndBodyToken(_Base):
    def test_envelope_deeper(self):
        self.assertTrue(services._sepay_envelope_error_any(
            {"data": {"data": {"success": False}}}))
        self.assertTrue(services._sepay_envelope_error_any(
            {"payload": {"success": False}}))

    def test_envelope_messages_and_negative_code(self):
        for payload in ({"result": "failure"},
                        {"message": "Token expired"},
                        {"message": "Invalid signature"},
                        {"message": "Too many requests"},
                        {"message": "Service unavailable"},
                        {"message": "Token không hợp lệ"},
                        {"code": -1}, {"code": "-1"}):
            with self.subTest(payload=payload):
                self.assertTrue(
                    services._sepay_envelope_error(payload))
        self.assertFalse(services._sepay_envelope_error(
            {"message": "Success"}))
        self.assertFalse(services._sepay_envelope_error({"code": 0}))

    def test_envelope_error_poll_not_recorded(self):
        with self.assertRaises(services.GymError):
            self._poll_json({"message": "Token expired",
                             "data": [self._tx()]})
        self.assertEqual(self._payments(), [])

    def test_body_token_nested_and_authorization(self):
        self.assertEqual(services._sepay_body_token(
            {"data": {"data": {"token": "abc"}}}), "abc")
        self.assertEqual(services._sepay_body_token(
            {"payload": {"token": "abc"}}), "abc")
        self.assertEqual(services._sepay_body_token(
            {"authorization": "Bearer abc"}), "abc")

    def test_body_token_webhook_recorded(self):
        payload = self._tx()
        payload["authorization"] = "Bearer tok"
        res = self._webhook(payload, token=None)
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(self._payments()), 1)


class TestPagination(_Base):
    def test_meta_json_string(self):
        self.assertTrue(services._sepay_has_next_page(
            {"meta": '{"total_pages": 3}'}, 1, 20))
        self.assertTrue(services._sepay_has_next_page(
            {"pagination": '{"has_next": true}'}, 1, 20))
        self.assertEqual(services._sepay_next_cursor(
            {"meta": '{"next_cursor": "abc"}'}), "abc")

    def test_links_next_dict_cursor(self):
        self.assertEqual(services._sepay_next_cursor(
            {"links": {"next": {"href": "http://x?cursor=abc"}}}),
            "abc")

    def test_meta_int_decimal_string(self):
        self.assertEqual(services._sepay_meta_int("3.0"), 3)
        self.assertEqual(services._sepay_meta_int("20,00"), 20)
        self.assertEqual(services._sepay_meta_int("1.000"), 1000)
        self.assertFalse(services._sepay_has_next_page(
            {"total": "20.0"}, 1, 20))

    def test_poll_meta_json_string_page_two(self):
        urls = []

        def body(url):
            if "&page=2" in url:
                return {"data": [self._tx(ref="197002")]}
            return {"data": [self._tx(ref="197001")],
                    "meta": '{"total_pages": 2}'}

        res = self._poll_json(body, urls=urls)
        self.assertTrue(res["paid"], res)
        self.assertEqual(len(self._payments()), 2)
        self.assertTrue(any("&page=2" in u for u in urls), urls)

    def test_poll_links_next_dict_cursor_page_two(self):
        urls = []

        def body(url):
            if "cursor=abc" in url:
                return {"data": [self._tx(ref="197002")]}
            return {"data": [self._tx(ref="197001")],
                    "links": {"next": {
                        "href": "http://x/transactions?cursor=abc"}}}

        res = self._poll_json(body, urls=urls)
        self.assertTrue(res["paid"], res)
        self.assertEqual(len(self._payments()), 2)


if __name__ == "__main__":
    unittest.main()
