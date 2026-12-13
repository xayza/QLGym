"""Vòng rà soát 182 — VietQR/SePay sâu lần mười hai.

T1 giờ chuyển: tên múi RFC 2822 đã lỗi thời (UT/GMT bare, EST/EDT/
    CST/CDT/MST/MDT/PST/PDT) và offset 2 chữ số (+07) đều bị coi rác,
    mất khóa chống trùng — cùng giao dịch qua poll và webhook thành
    hai ghi chú khác nhau, ghi tiền hai lần.
T2 phân trang sâu: total/cursor nằm ở data.data.meta.pagination
    không được nhận nên chỉ lấy trang 1, tiền trang sau mất hút;
    links dạng chuỗi URL trần cũng không được nhận; con trỏ chỉ nằm
    trong links.next (?cursor=...) thì không đi theo.
T3 envelope lỗi lồng trong data.data: kèm danh sách giao dịch mà vẫn
    ghi tiền là ghi theo phản hồi đã báo lỗi (mã SePay sai...).
T4 lồng hai lớp: giao dịch khóa theo id dưới "transactions" và
    envelope bọc data hai lớp (data.data.transactions) không được
    bóc nên tiền về mà báo "không khớp mã hóa đơn" / bỏ qua lặng lẽ.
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
            self.conn, {"full_name": "QR Một Tám Hai", "phone": "0900000182"})
        self.subscription = services.create_subscription(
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

    def _tx(self, amount, ref, date="2026-12-10 10:00:00"):
        return {"id": ref, "transferAmount": amount, "content": self.code,
                "transaction_date": date}

    def _payments(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT invoice_id, amount_vnd, note FROM payments ORDER BY id")]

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
            url = req.full_url
            if urls is not None:
                urls.append(url)
            raw = body(url) if callable(body) else body
            return FakeResp(raw)

        with patch("app.services.urllib.request.urlopen", side_effect=fake):
            return services.check_sepay_payment(self.conn, self.invoice["id"])

    def _poll_json(self, payload, urls=None):
        return self._poll_body(json.dumps(payload).encode(), urls=urls)

    def _webhook(self, payload, token="tok"):
        return services.apply_sepay_webhook(self.conn, payload, token)

    def _audit_unmatched(self):
        return [r[0] for r in self.conn.execute(
            "SELECT detail FROM audit_logs WHERE action='sepay_unmatched'")]


class TestTxDateZones(_Base):
    def test_month_name_ut_and_bare_gmt_are_utc(self):
        self.assertEqual(services._sepay_tx_date("Wed, 09 Dec 2026 03:00:00 UT"),
                         "2026-12-09 10:00:00")
        self.assertEqual(services._sepay_tx_date("09 Dec 2026 21:00:00 GMT"),
                         "2026-12-10 04:00:00")
        self.assertEqual(services._sepay_tx_date("09 Dec 2026 21:00:00 UT"),
                         "2026-12-10 04:00:00")

    def test_month_name_us_zones(self):
        self.assertEqual(services._sepay_tx_date("09 Dec 2026 21:00:00 EST"),
                         "2026-12-10 09:00:00")
        self.assertEqual(services._sepay_tx_date("09 Dec 2026 21:00:00 EDT"),
                         "2026-12-10 08:00:00")
        self.assertEqual(services._sepay_tx_date("09 Dec 2026 21:00:00 PST"),
                         "2026-12-10 12:00:00")
        self.assertEqual(services._sepay_tx_date("09 Dec 2026 21:00:00 PDT"),
                         "2026-12-10 11:00:00")

    def test_month_name_two_digit_offset(self):
        self.assertEqual(services._sepay_tx_date("09 Dec 2026 21:00:00 +07"),
                         "2026-12-09 21:00:00")
        self.assertEqual(services._sepay_tx_date("09 Dec 2026 21:00:00 -05"),
                         "2026-12-10 09:00:00")

    def test_iso_zone_suffix(self):
        self.assertEqual(services._sepay_tx_date("2026-12-09 21:00:00 UT"),
                         "2026-12-10 04:00:00")
        self.assertEqual(services._sepay_tx_date("2026-12-09 21:00:00 GMT"),
                         "2026-12-10 04:00:00")
        self.assertEqual(services._sepay_tx_date("2026-12-09 21:00:00 EST"),
                         "2026-12-10 09:00:00")

    def test_bad_hour_minute_still_garbage(self):
        # Vong 214: 24:00 la nua dem hom sau nhu moi duong runtime,
        # khong con la rac; 21:60/25:00 van rac.
        self.assertEqual(services._sepay_tx_date("09 Dec 2026 24:00:00"),
                         "2026-12-10 00:00:00")
        self.assertEqual(services._sepay_tx_date("09 Dec 2026 21:60:00"), "")
        self.assertEqual(services._sepay_tx_date("2026-12-09 25:00:00"), "")
        self.assertEqual(services._sepay_tx_date("09 Dec 2026 21:00:00 GMT+24:00"), "")
        self.assertEqual(services._sepay_tx_date("09 Dec 2026 21:00:00 GMT+07:60"), "")

    def test_month_name_gmt_offset_with_seconds_guard(self):
        # Guard vòng 167: giây sau offset bỏ qua, không phải rác.
        self.assertEqual(services._sepay_tx_date("09 Dec 2026 21:00:00 GMT+07:30:45"),
                         "2026-12-09 20:30:00")


class TestPollDeepPagination(_Base):
    def test_deep_total_in_meta_pagination_fetches_page2(self):
        urls = []

        def body(url):
            if "&page=2" in url:
                return json.dumps({"data": {"transactions": [self._tx(300000, "P2")]}}).encode()
            return json.dumps({"data": {"transactions": [self._tx(300000, "P1")],
                                        "meta": {"pagination": {"total": 40}}}}).encode()

        result = self._poll_body(body, urls=urls)
        self.assertEqual(len(urls), 2)
        self.assertTrue(result["fully_paid"])
        self.assertEqual([p[1] for p in self._payments()], [300000, 300000])

    def test_deep_cursor_in_meta_pagination_follows(self):
        urls = []

        def body(url):
            if "cursor=abc" in url:
                return json.dumps({"data": {"transactions": []}}).encode()
            return json.dumps({"data": {"transactions": [self._tx(300000, "P1")],
                                        "meta": {"pagination": {"next_cursor": "abc"}}}}).encode()

        self._poll_body(body, urls=urls)
        self.assertEqual(len(urls), 2)
        self.assertIn("cursor=abc", urls[1])
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_links_plain_string_counts_as_next_page(self):
        urls = []

        def body(url):
            if "&page=2" in url:
                return json.dumps({"data": {"transactions": []}}).encode()
            return json.dumps({"data": {"transactions": [self._tx(300000, "P1")],
                                        "links": "https://example.com/?page=2"}}).encode()

        self._poll_body(body, urls=urls)
        self.assertEqual(len(urls), 2)

    def test_cursor_extracted_from_links_next_url(self):
        urls = []

        def body(url):
            if "cursor=xyz" in url:
                return json.dumps({"data": {"transactions": []}}).encode()
            return json.dumps({"data": {"transactions": [self._tx(300000, "P1")],
                                        "pagination": {"links": {"next": "https://example.com/?cursor=xyz"}}}}).encode()

        self._poll_body(body, urls=urls)
        self.assertEqual(len(urls), 2)
        self.assertIn("cursor=xyz", urls[1])

    def test_envelope_error_inside_data_raises(self):
        with self.assertRaises(services.GymError):
            self._poll_json({"data": {"success": False, "error": "Invalid token",
                                      "transactions": [self._tx(300000, "P1")]}})
        self.assertEqual(self._payments(), [])

    def test_envelope_message_inside_data_raises(self):
        with self.assertRaises(services.GymError):
            self._poll_json({"data": {"message": "Invalid token",
                                      "transactions": [self._tx(300000, "P1")]}})
        self.assertEqual(self._payments(), [])


class TestPollDeepNesting(_Base):
    def test_transactions_dict_keyed_records(self):
        result = self._poll_json({"data": {"transactions": {"1001": self._tx(300000, "P1")}}})
        self.assertTrue(result["paid"])
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_top_transactions_dict_keyed_records(self):
        result = self._poll_json({"transactions": {"1001": self._tx(300000, "P1")}})
        self.assertTrue(result["paid"])
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_data_data_transactions_records(self):
        result = self._poll_json({"data": {"data": {"transactions": [self._tx(300000, "P1")]}}})
        self.assertTrue(result["paid"])
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_list_element_dict_keyed_records(self):
        result = self._poll_json({"data": [{"1001": self._tx(300000, "P1")}]})
        self.assertTrue(result["paid"])
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_list_element_wrapped_tx_records(self):
        result = self._poll_json({"data": [{"data": self._tx(300000, "P1")}]})
        self.assertTrue(result["paid"])
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_transactions_dict_keyed_plus_sibling_records_both(self):
        result = self._poll_json({"data": {"transactions": {"1001": self._tx(300000, "P1")},
                                          "1002": self._tx(300000, "P2")}})
        self.assertTrue(result["fully_paid"])
        self.assertEqual([p[1] for p in self._payments()], [300000, 300000])

    def test_json_string_transactions_guard(self):
        result = self._poll_json({"data": {"transactions": json.dumps([self._tx(300000, "P1")])}})
        self.assertTrue(result["paid"])
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_two_codes_one_match_skipped_guard(self):
        tx = self._tx(300000, "P1")
        tx["content"] = self.code + " HD999999"
        result = self._poll_json({"data": {"transactions": [tx]}})
        self.assertFalse(result["paid"])
        self.assertEqual(self._payments(), [])


class TestWebhookDeepNesting(_Base):
    def test_dict_keyed_under_transactions(self):
        result = self._webhook({"data": {"transactions": {"1001": self._tx(300000, "P1")}}})
        self.assertTrue(result["ok"])
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_data_data_transactions(self):
        result = self._webhook({"data": {"data": {"transactions": [self._tx(300000, "P1")]}}})
        self.assertTrue(result["ok"])
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_list_plus_dict_keyed_sibling_records_both(self):
        result = self._webhook({"data": {"transactions": [self._tx(300000, "P1")],
                                         "1002": self._tx(300000, "P2")}})
        self.assertTrue(result["ok"])
        self.assertEqual(result["recorded"], 2)
        self.assertEqual([p[1] for p in self._payments()], [300000, 300000])

    def test_envelope_error_inside_data_rejected(self):
        result = self._webhook({"data": {"success": False, "error": "Invalid token",
                                         "transactions": [self._tx(300000, "P1")]}})
        self.assertFalse(result["ok"])
        self.assertEqual(self._payments(), [])

    def test_single_bare_twice_ambiguous_audit_once_guard(self):
        tx = {"transferAmount": 300000, "content": self.code}
        first = self._webhook(tx)
        second = self._webhook(tx)
        self.assertTrue(first["ok"])
        self.assertTrue(second.get("duplicate"))
        self.assertEqual([p[1] for p in self._payments()], [300000])
        self.assertEqual(len(self._audit_unmatched()), 1)

    def test_unmatched_cancelled_resend_one_audit_guard(self):
        # Hóa đơn hủy đời cũ (đặt trực tiếp như các vòng trước vẫn làm
        # với trạng thái legacy): tiền về chỉ ghi nhật ký hoàn, gửi
        # lại không spam thêm dòng.
        self.conn.execute("UPDATE invoices SET status='cancelled' WHERE id=?",
                          (self.invoice["id"],))
        self.conn.commit()
        self.assertEqual(self._webhook(self._tx(300000, "P1"))["ok"], False)
        self.assertEqual(self._webhook(self._tx(300000, "P1"))["ok"], False)
        self.assertEqual(len(self._audit_unmatched()), 1)


class TestRefsAndQr(_Base):
    def test_poll_int_ref_webhook_str_ref_duplicate(self):
        self._poll_json({"data": {"transactions": [self._tx(300000, 123)]}})
        result = self._webhook(self._tx(300000, "123"))
        self.assertTrue(result.get("duplicate"))
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_ref_zero_padded_duplicate(self):
        self._poll_json({"data": {"transactions": [self._tx(300000, "0123")]}})
        result = self._webhook(self._tx(300000, "123"))
        self.assertTrue(result.get("duplicate"))
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_bank_txn_id_vs_txn_ref_duplicate(self):
        tx = {"bank_transaction_id": "BT1", "transferAmount": 300000,
              "content": self.code, "transaction_date": "2026-12-10 10:00:00"}
        self._poll_json({"data": {"transactions": [tx]}})
        result = self._webhook({"txn_ref": "BT1", "transferAmount": 300000,
                                "content": self.code,
                                "transaction_date": "2026-12-10 10:00:00"})
        self.assertTrue(result.get("duplicate"))
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_qr_bank_lowercase_stored_guard(self):
        self.conn.execute("UPDATE app_settings SET value='mb' WHERE key='vietqr_bank'")
        self.conn.commit()
        settings = services.get_vietqr_settings(self.conn)
        self.assertEqual(settings["bank"], "MB")
        self.assertTrue(settings["configured"])
        self.assertIsNotNone(services.vietqr_url(self.conn, dict(self.invoice), 300000))

    def test_qr_account_name_100_ok_101_none_guard(self):
        for size, expected in ((100, True), (101, False)):
            self.conn.execute(
                "UPDATE app_settings SET value=? WHERE key='vietqr_account_name'",
                ("A" * size,))
            self.conn.commit()
            url = services.vietqr_url(self.conn, dict(self.invoice), 300000)
            self.assertEqual(url is not None, expected, f"ten {size} ky tu")

    def test_qr_invoice_code_missing_falls_back_to_id_guard(self):
        invoice = dict(self.invoice)
        invoice.pop("code", None)
        url = services.vietqr_url(self.conn, invoice, 300000)
        self.assertIsNotNone(url)
        self.assertIn("addInfo=HD000001", url)


class TestSepayTokenSettings(_Base):
    def test_token_whitespace_fullwidth_invisible_canonical(self):
        for raw in ("  SECRET  ", "ＳＥＣＲＥＴ", "SEC​RET"):
            services.update_vietqr_settings(self.conn, {"sepay_token": raw})
            self.assertEqual(services._sepay_stored_token(self.conn), "SECRET")

    def test_token_internal_space_rejected_guard(self):
        with self.assertRaises(services.GymError):
            services.update_vietqr_settings(self.conn, {"sepay_token": "SEC RET"})

    def test_token_null_clears_saved_guard(self):
        services.update_vietqr_settings(self.conn, {"sepay_token": None})
        self.assertEqual(services._sepay_stored_token(self.conn), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
