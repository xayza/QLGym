"""Vòng rà soát 30 — VietQR/SePay/thu tiền sâu.

AA1 giao dịch ra (transferType=out) vẫn ghi thu; AA2 mã HD 7 số khớp nhầm
hóa đơn 6 số, mã có khoảng trắng/gạch không nhận, nội dung 2 mã ghi bừa;
AA3 số tiền chuỗi nhóm nghìn/bool/inf/khổng lồ + ref/ngày rác + offset giờ
gây ghi trùng; AA4 tiền thừa/đã trả đủ mất dấu vết; AA5 poll chỉ ghi 1 khoản
một phần rồi báo như đã trả đủ; AA6 cài đặt VietQR nhận kiểu/độ dài rác;
AA7 ngày thanh toán biên nhận/hồ sơ lệch múi giờ.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        self.member = services.create_member(self.conn, {"full_name": "QR Ba Mươi", "phone": "0900003001"})
        services.create_subscription(self.conn, {"member_id": self.member["id"], "plan_id": plan["id"]})
        self.invoice = services.list_invoices(self.conn, self.member["id"])[0]
        services.update_vietqr_settings(
            self.conn,
            {"bank": "MB", "account": "123456789", "account_name": "CLUB GYM BẮC CƯỜNG", "sepay_token": "tok"},
        )

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _fake(self, items):
        body = json.dumps({"data": items}).encode()

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return body

        return FakeResp()

    def _poll(self, items):
        with patch("app.services.urllib.request.urlopen", return_value=self._fake(items)):
            return services.check_sepay_payment(self.conn, self.invoice["id"])

    def _payments(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT amount_vnd, note FROM payments ORDER BY id").fetchall()]

    def _unmatched(self):
        return [r[0] for r in self.conn.execute(
            "SELECT detail FROM audit_logs WHERE action = 'sepay_unmatched' ORDER BY id").fetchall()]


class DirectionAndCodeTest(_Base):
    def test_outgoing_webhook_not_credited(self):
        res = services.apply_sepay_webhook(
            self.conn,
            {"content": self.invoice["code"], "transferAmount": 300000, "transferType": "out", "id": 1},
            "tok",
        )
        self.assertFalse(res["ok"])
        self.assertEqual(self._payments(), [])

    def test_outgoing_poll_item_not_credited(self):
        res = self._poll([{
            "transfer_type": "out", "amount_out": 300000, "transferAmount": 300000,
            "transaction_content": self.invoice["code"], "reference_number": "O1",
        }])
        self.assertFalse(res["paid"])
        self.assertEqual(self._payments(), [])

    def test_amount_in_zero_does_not_fall_back_to_transfer_amount(self):
        res = self._poll([{
            "amount_in": 0, "amount_out": 300000, "transferAmount": 300000,
            "transaction_content": self.invoice["code"], "reference_number": "O2",
        }])
        self.assertFalse(res["paid"])
        self.assertEqual(self._payments(), [])

    def test_seven_digit_code_does_not_match_six_digit_invoice(self):
        res = services.apply_sepay_webhook(
            self.conn,
            {"content": self.invoice["code"] + "2", "transferAmount": 100000, "id": "C1"},
            "tok",
        )
        self.assertFalse(res["ok"])
        self.assertEqual(self._payments(), [])
        res = self._poll([{
            "amount_in": 100000, "transaction_content": self.invoice["code"] + "2",
            "reference_number": "C2",
        }])
        self.assertFalse(res["paid"])
        self.assertEqual(self._payments(), [])

    def test_spaced_and_lowercase_code_accepted(self):
        code = self.invoice["code"]
        res = services.apply_sepay_webhook(
            self.conn,
            {"content": f"thanh toan {code[:2].lower()} {code[2:]}", "transferAmount": 100000, "id": "C3"},
            "tok",
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(self._payments(), [(100000, "SePay #C3")])

    def test_content_with_two_invoice_codes_credits_neither(self):
        res = services.apply_sepay_webhook(
            self.conn,
            {"content": f"HD999999 {self.invoice['code']}", "transferAmount": 100000, "id": "C4"},
            "tok",
        )
        self.assertFalse(res["ok"])
        self.assertEqual(self._payments(), [])


class AmountAndNoteTest(_Base):
    def test_grouped_thousands_string_amount(self):
        res = services.apply_sepay_webhook(
            self.conn,
            {"content": self.invoice["code"], "transferAmount": "300.000", "id": "M1"},
            "tok",
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(self._payments(), [(300000, "SePay #M1")])

    def test_bool_inf_and_huge_amounts_rejected_softly(self):
        for amt in (True, "inf", "-inf", "nan", "1e30", 10**30):
            res = services.apply_sepay_webhook(
                self.conn,
                {"content": self.invoice["code"], "transferAmount": amt, "id": str(amt)},
                "tok",
            )
            self.assertFalse(res["ok"], amt)
        self.assertEqual(self._payments(), [])

    def test_offset_datetime_dedupes_against_naive_vn_time(self):
        res = services.apply_sepay_webhook(
            self.conn,
            {"content": self.invoice["code"], "transferAmount": 100000,
             "transactionDate": "2026-12-08 10:00:00"},
            "tok",
        )
        self.assertTrue(res["ok"], res)
        res = self._poll([{
            "amount_in": 100000, "transaction_content": self.invoice["code"],
            "transaction_date": "2026-12-08T03:00:00Z",
        }])
        self.assertTrue(res["paid"])
        self.assertEqual(len(self._payments()), 1, self._payments())

    def test_garbage_ref_and_date_do_not_pollute_note(self):
        res = services.apply_sepay_webhook(
            self.conn,
            {"content": self.invoice["code"], "transferAmount": 100000,
             "id": {"x": 1}, "transactionDate": "garbage-date"},
            "tok",
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(self._payments(), [(100000, "SePay")])


class ExcessAndAlreadyPaidTest(_Base):
    def test_overpay_excess_is_audited_for_refund(self):
        res = services.apply_sepay_webhook(
            self.conn,
            {"content": self.invoice["code"], "transferAmount": 500000, "id": "E1"},
            "tok",
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(self._payments(), [(300000, "SePay #E1")])
        self.assertTrue(any("200.000" in d and "thừa" in d for d in self._unmatched()), self._unmatched())
        # Gửi lại cùng giao dịch không spam nhật ký thừa.
        services.apply_sepay_webhook(
            self.conn,
            {"content": self.invoice["code"], "transferAmount": 500000, "id": "E1"},
            "tok",
        )
        self.assertEqual(len(self._unmatched()), 1)

    def test_transfer_to_already_paid_invoice_is_audited(self):
        services.record_payment(
            self.conn, {"invoice_id": self.invoice["id"], "amount_vnd": 300000, "method": "cash"})
        res = services.apply_sepay_webhook(
            self.conn,
            {"content": self.invoice["code"], "transferAmount": 300000, "id": "E2"},
            "tok",
        )
        self.assertFalse(res["ok"])
        self.assertTrue(any("đã thanh toán đủ" in d for d in self._unmatched()), self._unmatched())
        self.assertEqual(len(self._payments()), 1)

    def test_poll_new_transfer_after_manual_full_payment_is_audited(self):
        services.record_payment(
            self.conn, {"invoice_id": self.invoice["id"], "amount_vnd": 300000, "method": "cash"})
        res = self._poll([{
            "amount_in": 300000, "transaction_content": self.invoice["code"],
            "reference_number": "E3",
        }])
        self.assertTrue(res["paid"])
        self.assertTrue(any("đã thanh toán đủ" in d for d in self._unmatched()), self._unmatched())
        self.assertEqual(len(self._payments()), 1)

    def test_poll_recorded_tx_after_full_payment_not_false_unmatched(self):
        services.apply_sepay_webhook(
            self.conn,
            {"content": self.invoice["code"], "transferAmount": 300000, "id": "E4"},
            "tok",
        )
        res = self._poll([{
            "amount_in": 300000, "transaction_content": self.invoice["code"],
            "reference_number": "E4",
        }])
        self.assertTrue(res["paid"])
        self.assertEqual(self._unmatched(), [])


class PollPartialTest(_Base):
    def test_poll_records_all_partial_transfers_in_one_response(self):
        res = self._poll([
            {"amount_in": 100000, "transaction_content": self.invoice["code"], "reference_number": "P1"},
            {"amount_in": 100000, "transaction_content": self.invoice["code"], "reference_number": "P2"},
        ])
        self.assertEqual(self._payments(), [(100000, "SePay #P1"), (100000, "SePay #P2")])
        self.assertEqual(res["amount"], 200000)
        self.assertEqual(res["debt_vnd"], 100000)
        self.assertFalse(res["fully_paid"])

    def test_poll_partial_reports_remaining_debt(self):
        res = self._poll([
            {"amount_in": 100000, "transaction_content": self.invoice["code"], "reference_number": "P3"},
        ])
        self.assertTrue(res["paid"])
        self.assertFalse(res["fully_paid"])
        self.assertEqual(res["debt_vnd"], 200000)

    def test_poll_error_envelope_and_bad_shape_raise_friendly(self):
        for body in (
            json.dumps({"success": False, "data": [{
                "amount_in": 100000, "transaction_content": self.invoice["code"]}]}).encode(),
            json.dumps({"data": "x"}).encode(),
        ):
            class FakeResp:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def read(self):
                    return body

            with patch("app.services.urllib.request.urlopen", return_value=FakeResp()):
                with self.assertRaises(services.GymError):
                    services.check_sepay_payment(self.conn, self.invoice["id"])
        self.assertEqual(self._payments(), [])

    def test_poll_http_error_friendly(self):
        err = urllib.error.HTTPError("https://userapi.sepay.vn", 401, "unauthorized", None, None)
        with patch("app.services.urllib.request.urlopen", side_effect=err):
            with self.assertRaises(services.GymError):
                services.check_sepay_payment(self.conn, self.invoice["id"])


class SettingsTest(_Base):
    def test_settings_reject_wrong_types_and_lengths(self):
        bad_payloads = [
            {"bank": "MB", "account": "123456789", "account_name": ["X"]},
            {"bank": "MB", "account": "1" * 100, "account_name": "X"},
            {"bank": "MB", "account": "123456789", "account_name": "A" * 500},
            {"bank": "123", "account": "123456789", "account_name": "X"},
            {"bank": "MB", "account": "123456789", "account_name": "X", "sepay_token": ["tok"]},
            {"bank": "MB", "account": "123456789", "account_name": "X", "sepay_token": "a b"},
            {"bank": "MB", "account": "123456789", "account_name": "X\nY"},
        ]
        for payload in bad_payloads:
            with self.assertRaises(services.GymError, msg=str(payload)):
                services.update_vietqr_settings(self.conn, payload)

    def test_account_name_with_diacritics_and_specials_quoted_in_url(self):
        services.update_vietqr_settings(
            self.conn,
            {"bank": "mb", "account": "123456789", "account_name": "CLUB GYM BẮC CƯỜNG & CO"},
        )
        url = services.vietqr_url(self.conn, self.invoice, 300000)
        self.assertIn("/MB-123456789-compact2.png", url)
        self.assertIn("accountName=CLUB%20GYM", url)
        self.assertIn("%26", url)
        self.assertNotIn(" & ", url)


class ReceiptDateAndRaceTest(_Base):
    def test_invoice_payment_dates_localized(self):
        services.record_payment(
            self.conn, {"invoice_id": self.invoice["id"], "amount_vnd": 300000, "method": "cash"})
        self.conn.execute("UPDATE payments SET paid_at = '2026-12-07 17:30:00'")
        self.conn.commit()
        invoice = services.list_invoices(self.conn, self.member["id"])[0]
        self.assertEqual(invoice["last_paid_at"], services._to_local_text("2026-12-07 17:30:00"))
        detail = services.member_detail(self.conn, self.member["id"])
        self.assertEqual(detail["payments"][0]["paid_at"], services._to_local_text("2026-12-07 17:30:00"))
        self.assertEqual(invoice["paid_vnd"], 300000)
        self.assertEqual(invoice["debt_vnd"], 0)

    def test_manual_and_webhook_race_never_overcollects(self):
        errors = []

        def manual():
            conn = init_db(self.db_path)
            try:
                services.record_payment(
                    conn, {"invoice_id": self.invoice["id"], "amount_vnd": 300000, "method": "cash"})
            except services.GymError:
                pass
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                conn.close()

        def webhook():
            conn = init_db(self.db_path)
            try:
                services.apply_sepay_webhook(
                    conn,
                    {"content": self.invoice["code"], "transferAmount": 300000, "id": "R1"},
                    "tok",
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=manual), threading.Thread(target=webhook)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        total = self.conn.execute("SELECT COALESCE(SUM(amount_vnd),0) FROM payments").fetchone()[0]
        self.assertEqual(total, 300000)
        self.assertEqual(services.invoice_debt(services.get_invoice(self.conn, self.invoice["id"])), 0)

    def test_deleted_sepay_payment_recreated_by_webhook_retry(self):
        # Khóa hành vi hiện tại: tiền thật đã về, admin xóa phiếu thu thì
        # webhook gửi lại ghi lại đúng khoản đó (không ghi đôi).
        services.apply_sepay_webhook(
            self.conn,
            {"content": self.invoice["code"], "transferAmount": 300000, "id": "D1"},
            "tok",
        )
        pay_id = self.conn.execute("SELECT id FROM payments").fetchone()[0]
        services.delete_payment(self.conn, pay_id)
        res = services.apply_sepay_webhook(
            self.conn,
            {"content": self.invoice["code"], "transferAmount": 300000, "id": "D1"},
            "tok",
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(self._payments(), [(300000, "SePay #D1")])


if __name__ == "__main__":
    unittest.main()
