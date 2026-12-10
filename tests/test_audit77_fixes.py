"""Vòng rà soát 77 — VietQR/SePay sâu lần ba.

CF1 hai khoản cùng số tiền không mã/không giờ bị kẹp theo nợ thì khoản
hai bị coi trùng (webhook theo lô mất hẳn); CF2 trường camelCase
amountIn/amountOut/addInfo/transferContent + type DR không nhận diện;
CF3 mã giao dịch vô hình/số thực/dài bị cắt trùng, mã HD toàn giác/
zero-width, giờ epoch dạng chuỗi + định dạng VN không đọc; CF4 cài đặt
cũ ngân hàng chữ thường/tài khoản có khoảng trắng không sinh QR mà badge
vẫn báo đã cấu hình, tên tài khoản vô hình lọt vào QR; CF5 envelope lỗi
biến thể vẫn ghi tiền ở poll/webhook, data dạng danh sách/đơn lẻ/lồng
không đọc, phản hồi gzip không giải; CF7 webhook chỉ nhận
X-Webhook-Token, header Authorization Apikey/Bearer + X-Api-Key bị chặn.
"""
from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

APP_DIR = Path(__file__).resolve().parent.parent


class _Base(unittest.TestCase):
    price = 300000

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        self.plan = services.create_plan(
            self.conn, {"name": "1 tháng", "price_vnd": self.price,
                        "duration_months": 1})
        self.member = services.create_member(
            self.conn, {"full_name": "QR Bảy Bảy", "phone": "0900007701"})
        services.create_subscription(
            self.conn, {"member_id": self.member["id"], "plan_id": self.plan["id"]})
        self.invoice = services.list_invoices(self.conn, self.member["id"])[0]
        services.update_vietqr_settings(
            self.conn,
            {"bank": "MB", "account": "123456789", "account_name": "CLUB GYM",
             "sepay_token": "tok"},
        )

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _poll_raw(self, payload, raw=None):
        body = raw if raw is not None else json.dumps(payload).encode()

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return body if n < 0 else body[:n]

        with patch("app.services.urllib.request.urlopen", return_value=FakeResp()):
            return services.check_sepay_payment(self.conn, self.invoice["id"])

    def _poll(self, items):
        return self._poll_raw({"data": items})

    def _payments(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT invoice_id, amount_vnd, note FROM payments ORDER BY id").fetchall()]

    def _webhook(self, payload):
        return services.apply_sepay_webhook(self.conn, payload, "tok")


class _Debt500(_Base):
    price = 500000


class BareCappedTest(_Debt500):
    def test_poll_two_identical_bare_capped_records_both_once(self):
        item = {"transaction_content": self.invoice["code"], "amount_in": 300000}
        res = self._poll([dict(item), dict(item)])
        self.assertTrue(res["fully_paid"], res)
        self.assertEqual([p[1] for p in self._payments()], [300000, 200000])
        excess = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action='sepay_unmatched'"
        ).fetchone()[0]
        self.assertEqual(excess, 1)
        # Hỏi lại cùng danh sách không ghi thêm.
        self._poll([dict(item), dict(item)])
        self.assertEqual([p[1] for p in self._payments()], [300000, 200000])

    def test_webhook_batch_two_identical_bare_capped_records_both(self):
        payload = {"content": self.invoice["code"], "transferAmount": 300000}
        res = self._webhook([dict(payload), dict(payload)])
        self.assertEqual(res["recorded"], 2, res)
        self.assertEqual([p[1] for p in self._payments()], [300000, 200000])
        res = self._webhook([dict(payload), dict(payload)])
        self.assertEqual(res["recorded"], 0, res)
        self.assertEqual([p[1] for p in self._payments()], [300000, 200000])


class CamelFieldsTest(_Base):
    def test_camel_amount_and_content_fields_record(self):
        cases = [
            {"id": "CF2-1", "content": self.invoice["code"], "amountIn": 10000},
            {"id": "CF2-2", "addInfo": self.invoice["code"],
             "transferAmount": 10000},
            {"id": "CF2-3", "transferContent": self.invoice["code"],
             "transferAmount": 10000},
            {"id": "CF2-4", "transactionContent": self.invoice["code"],
             "amount": 10000},
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                self.assertTrue(self._webhook(payload)["ok"])
        self.assertEqual(len(self._payments()), 4)

    def test_camel_amount_out_and_dr_not_recorded(self):
        for payload in [
            {"id": "CF2-O1", "content": self.invoice["code"],
             "amountOut": 100000, "transferAmount": 100000},
            {"id": "CF2-O2", "content": self.invoice["code"],
             "transferAmount": 100000, "type": "DR"},
            {"id": "CF2-O3", "content": self.invoice["code"],
             "amountIn": 0, "transferAmount": 100000},
        ]:
            with self.subTest(payload=payload):
                self.assertFalse(self._webhook(payload)["ok"])
        self.assertEqual(self._payments(), [])


class RefCodeDateTest(_Base):
    def test_invisible_ref_is_same_transaction(self):
        self.assertTrue(self._webhook(
            {"id": "123\u200b", "content": self.invoice["code"],
             "transferAmount": 100000})["ok"])
        res = self._webhook(
            {"id": "123", "content": self.invoice["code"],
             "transferAmount": 100000})
        self.assertTrue(res.get("duplicate"), res)
        self.assertEqual(len(self._payments()), 1)

    def test_ref_float_long_zeros_and_truncation_collision(self):
        self.assertEqual(services._sepay_ref(123.0), "123")
        self.assertEqual(
            services._sepay_ref("000000000000000000123"), "123")
        self.assertNotEqual(
            services._sepay_ref("x" * 130 + "A"),
            services._sepay_ref("x" * 130 + "B"))

    def test_code_fullwidth_and_zero_width(self):
        self.assertEqual(services._sepay_codes("ＨＤ０００００１"), ["HD000001"])
        self.assertEqual(services._sepay_codes("HD\u200b000001"), ["HD000001"])

    def test_epoch_string_and_vn_date(self):
        self.assertTrue(services._sepay_tx_date("1765252800"))
        self.assertEqual(
            services._sepay_tx_date("09/12/2026 10:00:00"),
            "2026-12-09 10:00:00")
        res = self._webhook(
            {"content": self.invoice["code"], "transferAmount": 100000,
             "transaction_date": "09/12/2026 10:00:00"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(self._payments()[0][2], "SePay 2026-12-09 10:00:00")


class LegacySettingsTest(_Base):
    def _set(self, key, value):
        services.set_setting(self.conn, key, value)
        self.conn.commit()

    def test_legacy_lowercase_bank_spaced_account_still_qr(self):
        self._set("vietqr_bank", "mb")
        self._set("vietqr_account", "1234 56789")
        settings = services.get_vietqr_settings(self.conn)
        self.assertTrue(settings["configured"], settings)
        url = services.vietqr_url(self.conn, self.invoice, 100000)
        self.assertIn("/MB-123456789-", url or "")

    def test_legacy_junk_settings_not_configured(self):
        self._set("vietqr_bank", "../MB")
        settings = services.get_vietqr_settings(self.conn, for_role="trainer")
        self.assertFalse(settings["configured"], settings)

    def test_legacy_invisible_account_name_no_qr(self):
        self._set("vietqr_account_name", "CLUB\u200b GYM\u202e")
        self.assertIsNone(services.vietqr_url(self.conn, self.invoice, 100000))


class EnvelopeDataTest(_Base):
    def test_poll_error_envelope_variants_raise(self):
        item = {"id": "CF5", "amount_in": 100000,
                "transaction_content": self.invoice["code"]}
        for head in [
            {"status": "unauthorized"}, {"code": "UNAUTHORIZED"},
            {"error": ["bad key"]}, {"error": 401},
            {"status": "invalid_token"},
        ]:
            with self.subTest(head=head):
                with self.assertRaises(services.GymError):
                    self._poll_raw({**head, "data": [item]})
        self.assertEqual(self._payments(), [])

    def test_webhook_error_envelope_not_recorded(self):
        for head in [{"success": False}, {"status": "unauthorized"}]:
            with self.subTest(head=head):
                res = self._webhook(
                    {**head, "id": "CF5W", "content": self.invoice["code"],
                     "transferAmount": 100000})
                self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])

    def test_poll_single_dict_transaction(self):
        res = self._poll_raw({"data": {
            "id": "CF5S", "transaction_content": self.invoice["code"],
            "amount_in": 100000}})
        self.assertTrue(res["paid"], res)
        self.assertEqual([p[1] for p in self._payments()], [100000])

    def test_webhook_data_list_and_nested(self):
        res = self._webhook({"data": [
            {"id": "CF5L", "content": self.invoice["code"],
             "transferAmount": 100000}]})
        self.assertEqual(res.get("recorded"), 1, res)
        res = self._webhook({"data": {"transaction": {
            "id": "CF5N", "content": self.invoice["code"],
            "transferAmount": 100000}}})
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(self._payments()), 2)

    def test_poll_gzip_response(self):
        raw = gzip.compress(json.dumps({"data": [{
            "id": "CF5G", "transaction_content": self.invoice["code"],
            "amount_in": 100000}]}).encode())
        res = self._poll_raw(None, raw=raw)
        self.assertTrue(res["paid"], res)
        self.assertEqual([p[1] for p in self._payments()], [100000])


class WebhookAuthHeaderTest(unittest.TestCase):
    PORT = 18777

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        db = Path(cls.tmp.name) / "wh77.db"
        conn = init_db(db)
        plan = services.create_plan(
            conn, {"name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        member = services.create_member(
            conn, {"full_name": "QR Header", "phone": "0900007702"})
        services.create_subscription(
            conn, {"member_id": member["id"], "plan_id": plan["id"]})
        cls.invoice = services.list_invoices(conn, member["id"])[0]
        services.update_vietqr_settings(
            conn, {"bank": "MB", "account": "123456789",
                   "account_name": "CLUB", "sepay_token": "tok77"})
        conn.close()
        env = dict(os.environ, QLGYM_DB=str(db))
        cls.proc = subprocess.Popen(
            [sys.executable, "run.py", "--port", str(cls.PORT), "--no-browser"],
            cwd=str(APP_DIR), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{cls.PORT}/", timeout=1) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("không khởi động được server test vòng 77")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def _request(self, body, headers):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.PORT}/api/webhooks/sepay",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", **headers},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode(errors="replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors="replace")

    def test_authorization_apikey_and_x_api_key_headers(self):
        for i, headers in enumerate([
            {"Authorization": "Apikey tok77"},
            {"Authorization": "Bearer tok77"},
            {"X-Api-Key": "tok77"},
        ]):
            with self.subTest(headers=headers):
                status, body = self._request(
                    {"id": f"WH77-{i}", "content": self.invoice["code"],
                     "transferAmount": 10000}, headers)
                self.assertEqual(status, 200, body)
                self.assertTrue(json.loads(body)["ok"], body)


if __name__ == "__main__":
    unittest.main()
