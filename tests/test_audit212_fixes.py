"""Vòng rà soát 212 — VietQR/SePay sâu lần mười lăm.

A Nhóm nghìn đuôi 000 bị cắt thành thập phân: tiền "1.000.000" ghi
   1.000đ, tài khoản lưu "123.456.000" sinh QR sai tài khoản 123456.
B Giờ chuyển múi tên MSK/PKT/NPT/AWST/AEST/NZST/AKST/WET..., hậu tố
   UTC trần, ngày 09-Dec-2026 và chú thích (GMT+07:00) trả rỗng.
C Mã HD ngăn bởi gạch dài/chấm phẩy/ngoặc vuông... không khớp.
D Trạng thái ghép (insufficient_funds, chờ xác nhận...) và hướng
   withdrawal_request/chuyển khoản đi vẫn ghi thu.
E Envelope message Forbidden/Server error/Token đã hết hạn... vẫn ghi
   tiền; ngược lại error="null"/"false" chặn oan khoản thật.
F Poll lồng data 3 lớp / danh sách + giao dịch lẻ trùng nhau ghi tiền
   hai lần; tín hiệu trang sau next/record_count không được nhận.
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
            self.conn, {"full_name": "QR Hai Mười Hai",
                        "phone": "0900000212"})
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

    def _tx(self, amount=300000, ref="212001",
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


class TestGroupedThousandsTail(_Base):
    def test_amount_grouped_tail_000_not_decimal(self):
        for raw, expected in (
                ("1.000.000", 1000000), ("1,000,000", 1000000),
                ("300.000.000", 300000000), ("12.345.000", 12345000),
                ("5.000.000", 5000000), ("1.000.000.000", 1000000000),
                ("-1.000.000", -1000000), ("1.000.000đ", 1000000),
                ("1.000.000 VND", 1000000)):
            with self.subTest(raw=raw):
                self.assertEqual(
                    services._sepay_amount_value(raw), expected)

    def test_amount_decimal_tail_guards(self):
        for raw, expected in (
                ("300000.000", 300000), ("1.000.00", 1000),
                ("300.000.00", 300000), ("1.000,000", 1000),
                ("1,000.000", 1000), ("1.234.567,00", 1234567),
                ("1,234,567.00", 1234567), ("300.000,50", 0)):
            with self.subTest(raw=raw):
                self.assertEqual(
                    services._sepay_amount_value(raw), expected)

    def test_webhook_million_grouped_records_full(self):
        res = self._webhook(self._tx(amount="1.000.000"))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["amount"], 600000)
        self.assertEqual([p[1] for p in self._payments()], [600000])
        excess = [r[0] for r in self.conn.execute(
            "SELECT detail FROM audit_logs"
            " WHERE action='sepay_unmatched'")]
        self.assertEqual(len(excess), 1)
        self.assertIn("400.000", excess[0])

    def test_account_grouped_tail_000_keeps_digits(self):
        for raw, expected in (
                ("123.456.000", "123456000"),
                ("123,456,000", "123456000"),
                ("1.234.000", "1234000")):
            with self.subTest(raw=raw):
                self.assertEqual(
                    services._vietqr_account_text(raw), expected)

    def test_account_decimal_tail_guards(self):
        for raw, expected in (
                ("123456.000", "123456"), ("123456.00", "123456"),
                ("123.456.00", "123456"), ("123456.50", "123456.50")):
            with self.subTest(raw=raw):
                self.assertEqual(
                    services._vietqr_account_text(raw), expected)

    def test_qr_uses_grouped_account_full(self):
        self.conn.execute(
            "UPDATE app_settings SET value='123.456.000'"
            " WHERE key='vietqr_account'")
        self.conn.commit()
        self.assertEqual(
            services.get_vietqr_settings(self.conn)["account"],
            "123456000")
        url = services.vietqr_url(self.conn, self.invoice, 300000)
        self.assertIn("MB-123456000-", url)


class TestTxDateZones(_Base):
    def test_zone_names_convert_to_vn(self):
        for raw, expected in (
                ("2026-12-09 21:00:00 MSK", "2026-12-10 01:00:00"),
                ("2026-12-09 21:00:00 PKT", "2026-12-09 23:00:00"),
                ("2026-12-09 21:00:00 NPT", "2026-12-09 22:15:00"),
                ("2026-12-09 21:00:00 AWST", "2026-12-09 20:00:00"),
                ("2026-12-09 21:00:00 ACST", "2026-12-09 18:30:00"),
                ("2026-12-09 21:00:00 AEST", "2026-12-09 18:00:00"),
                ("2026-12-09 21:00:00 AEDT", "2026-12-09 17:00:00"),
                ("2026-12-09 21:00:00 NZST", "2026-12-09 16:00:00"),
                ("2026-12-09 21:00:00 NZDT", "2026-12-09 15:00:00"),
                ("2026-12-09 21:00:00 AKST", "2026-12-10 13:00:00"),
                ("2026-12-09 21:00:00 AKDT", "2026-12-10 12:00:00"),
                ("2026-12-09 21:00:00 HST", "2026-12-10 14:00:00"),
                ("2026-12-09 21:00:00 WET", "2026-12-10 04:00:00"),
                ("2026-12-09 21:00:00 WEST", "2026-12-10 03:00:00"),
                ("2026-12-09 21:00:00 SAST", "2026-12-10 02:00:00"),
                ("2026-12-09 14:00:00 UTC", "2026-12-09 21:00:00"),
                ("09 Dec 2026 14:00:00 UTC", "2026-12-09 21:00:00"),
                ("09 Dec 2026 21:00:00 MSK", "2026-12-10 01:00:00")):
            with self.subTest(raw=raw):
                self.assertEqual(services._sepay_tx_date(raw), expected)

    def test_dash_month_and_parenthetical_offset(self):
        for raw in ("09-Dec-2026 21:00:00", "Dec-09-2026 21:00:00",
                    "2026-12-09 21:00:00 (GMT+07:00)",
                    "2026-12-09 21:00:00 (+07:00)",
                    "09 Dec 2026 21:00:00 (GMT+7)"):
            with self.subTest(raw=raw):
                self.assertEqual(
                    services._sepay_tx_date(raw), "2026-12-09 21:00:00")

    def test_ambiguous_zones_still_rejected(self):
        for raw in ("2026-12-09 21:00:00 BST",
                    "2026-12-09 21:00:00 IST",
                    "2026-12-09 21:00:00 GST",
                    "2026-12-09 21:00:00 AST"):
            with self.subTest(raw=raw):
                self.assertEqual(services._sepay_tx_date(raw), "")

    def test_zone_date_dedup_across_paths(self):
        tx = self._tx(ref="")
        del tx["id"]
        tx["transaction_date"] = "2026-12-09 14:00:00 UTC"
        self.assertTrue(self._webhook(tx)["ok"])
        tx2 = dict(tx, transaction_date="2026-12-09 21:00:00")
        res = self._webhook(tx2)
        self.assertTrue(res.get("duplicate"), res)
        self.assertEqual(len(self._payments()), 1)


class TestHdSeparators(_Base):
    def test_separator_variants_match(self):
        for sep in ("–", "—", ";", ",", "[", "{", "~", "*", "&", "%",
                    "@", "\\", "'", '"', "<", "«", "·"):
            with self.subTest(sep=sep):
                self.assertEqual(
                    services._sepay_codes(f"HD{sep}000001"),
                    ["HD000001"])

    def test_separator_seven_digits_still_blocked(self):
        for sep in ("–", ";", "[", "~"):
            with self.subTest(sep=sep):
                self.assertEqual(
                    services._sepay_codes(f"HD{sep}0000012"), [])

    def test_webhook_endash_code_records(self):
        res = self._webhook(self._tx(content="chuyen HD–000001"))
        self.assertTrue(res["ok"], res)
        self.assertEqual([p[1] for p in self._payments()], [300000])


class TestStatusDirectionVocab(_Base):
    def test_compound_failed_statuses(self):
        for status in (
                "reversal", "voided_payment", "cancelled_by_bank",
                "expired_payment", "declined_by_issuer",
                "insufficient_funds", "insufficient_balance",
                "returned_to_sender", "refund_pending",
                "partially_refunded", "unconfirmed", "not_confirmed",
                "verification_failed", "otp_failed", "bi_huy",
                "da_bi_huy", "dang_cho_xu_ly", "cho_xac_nhan",
                "chua_xac_nhan", "huy_bo", "hoan_lai", "tra_lai",
                "pending_confirmation", "awaiting_payment", "in_review",
                "manual_review", "frozen", "locked"):
            with self.subTest(status=status):
                self.assertTrue(services._sepay_item_failed(
                    {"status": status}))

    def test_success_statuses_guard(self):
        for status in ("success", "completed", "paid", "approved",
                       "settled", "done", "ok"):
            with self.subTest(status=status):
                self.assertFalse(services._sepay_item_failed(
                    {"status": status}))

    def test_failed_status_webhook_not_recorded(self):
        res = self._webhook(self._tx(status="insufficient_funds"))
        self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])

    def test_compound_outgoing_directions(self):
        for direction in (
                "withdrawal_request", "cash_withdrawal",
                "atm_withdrawal", "chuyen_khoan_di", "chi_tieu",
                "thanh_toan_di", "out_transfer"):
            with self.subTest(direction=direction):
                self.assertTrue(services._sepay_is_outgoing(
                    {"direction": direction}))

    def test_incoming_directions_guard(self):
        for direction in ("in", "incoming", "credit", "CRDT", "CR",
                          "credit_transfer", "received"):
            with self.subTest(direction=direction):
                self.assertFalse(services._sepay_is_outgoing(
                    {"direction": direction}))


class TestEnvelope(_Base):
    def test_error_message_markers(self):
        for message in (
                "Forbidden", "Rate limit exceeded", "Server error",
                "Internal server error", "Bad request", "Not found",
                "Lỗi hệ thống", "Không có quyền", "Token đã hết hạn",
                "Chữ ký không hợp lệ", "Permission denied"):
            with self.subTest(message=message):
                self.assertTrue(services._sepay_envelope_error(
                    {"message": message, "data": []}))

    def test_error_null_string_not_error(self):
        for value in ("null", "false", "none", "0", "ok", "success"):
            with self.subTest(value=value):
                self.assertFalse(services._sepay_envelope_error(
                    {"error": value, "data": []}))

    def test_poll_error_null_records_money(self):
        res = self._poll_json({"error": "null", "data": [self._tx()]})
        self.assertTrue(res["paid"], res)
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_poll_forbidden_message_blocks(self):
        with self.assertRaises(services.GymError):
            self._poll_json(
                {"message": "Forbidden", "data": [self._tx()]})
        self.assertEqual(self._payments(), [])

    def test_envelope_success_guards(self):
        for payload in ({"success": True, "data": []},
                        {"message": "Success", "data": []},
                        {"code": 200, "data": []},
                        {"code": "0", "data": []}):
            with self.subTest(payload=payload):
                self.assertFalse(
                    services._sepay_envelope_error(payload))


class TestPollCollection(_Base):
    def test_poll_data_wrapped_thrice_bare_once(self):
        tx = {"transferAmount": 300000, "content": self.code}
        res = self._poll_json({"data": {"data": {"data": tx}}})
        self.assertEqual(res["amount"], 300000, res)
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_poll_list_plus_keyed_same_bare_once(self):
        tx = {"transferAmount": 300000, "content": self.code}
        res = self._poll_json(
            {"data": {"transactions": [dict(tx)], "1001": dict(tx)}})
        self.assertEqual(res["amount"], 300000, res)
        self.assertEqual(len(self._payments()), 1)

    def test_poll_list_plus_keyed_distinct_both(self):
        tx1 = self._tx(ref="212101")
        tx2 = self._tx(ref="212102",
                       date="2026-12-09 22:00:00")
        res = self._poll_json(
            {"data": {"transactions": [tx1], "1002": tx2}})
        self.assertEqual(res["amount"], 600000, res)
        self.assertEqual(len(self._payments()), 2)

    def test_poll_two_bare_in_list_still_both(self):
        tx = {"transferAmount": 300000, "content": self.code}
        res = self._poll_json({"data": [dict(tx), dict(tx)]})
        self.assertEqual(res["amount"], 600000, res)
        self.assertEqual(len(self._payments()), 2)

    def test_webhook_list_plus_keyed_same_bare_once(self):
        tx = {"transferAmount": 300000, "content": self.code}
        res = self._webhook(
            {"transactions": [dict(tx)], "1001": dict(tx)})
        self.assertEqual(res["recorded"], 1, res)
        self.assertEqual(len(self._payments()), 1)

    def test_has_next_page_next_and_record_count(self):
        for payload in (
                {"pagination": {"next": "https://x?page=2"}},
                {"meta": {"next": "https://x?page=2"}},
                {"next": "https://x?page=2"},
                {"data": {"next": "https://x?page=2"}},
                {"record_count": 45}, {"count_total": 45},
                {"meta": {"record_count": 45}}):
            with self.subTest(payload=payload):
                self.assertTrue(services._sepay_has_next_page(
                    payload, 1, 20))

    def test_has_next_page_guards(self):
        for payload in ({"next": None}, {"next": ""},
                        {"record_count": 20}, {"total": 20}):
            with self.subTest(payload=payload):
                self.assertFalse(services._sepay_has_next_page(
                    payload, 1, 20))

    def test_next_cursor_from_pagination_next(self):
        self.assertEqual(services._sepay_next_cursor(
            {"pagination": {"next": "https://x?cursor=abc"}}), "abc")
        self.assertEqual(services._sepay_next_cursor(
            {"meta": {"next": {"href": "https://x?cursor=xyz"}}}),
            "xyz")

    def test_poll_follows_pagination_next_page2(self):
        urls = []
        tx1 = self._tx(ref="212201")
        tx2 = self._tx(ref="212202", date="2026-12-09 22:00:00")

        def payload(url):
            if "&page=2" in url:
                return {"data": [tx2]}
            return {"data": [tx1],
                    "pagination": {"next": "https://x?page=2"}}

        res = self._poll_json(payload, urls=urls)
        self.assertEqual(res["amount"], 600000, res)
        self.assertTrue(any("&page=2" in u for u in urls), urls)


if __name__ == "__main__":
    unittest.main()
