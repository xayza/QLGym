"""Vòng rà soát 62 — VietQR/SePay sâu lần hai.

BA1 giao dịch tiền ra dạng amount_out/outgoing vẫn ghi thu; BA2 cùng mã
giao dịch ghi cho 2 hóa đơn, ghi chú thu tay giả "SePay #..." chặn khoản
thật, mã giao dịch 00123/123 ghi trùng; BA3 cài đặt VietQR cũ rác lọt
vào URL QR; BA4 envelope/danh sách poll biến thể + amount_in rỗng/rác
che số tiền dự phòng + giờ rác che giờ hợp lệ; BA5 trường webhook biến
thể (referenceNumber/transaction_id/transfer_content/memo/data lồng);
BA6 parse số tiền/mã HD/giờ giao dịch lỏng; BA7 webhook qua tên miền
công cộng (tunnel) bị chặn Host dù đúng token.
"""
from __future__ import annotations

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
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        self.plan = services.create_plan(
            self.conn, {"name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        self.member = services.create_member(
            self.conn, {"full_name": "QR Sáu Hai", "phone": "0900006201"})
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

    def _poll_raw(self, payload):
        body = json.dumps(payload).encode()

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


class OutgoingTest(_Base):
    def test_amount_out_only_not_recorded(self):
        res = self._webhook({"id": "O62", "content": self.invoice["code"],
                             "amount_out": 100000, "transferAmount": 100000})
        self.assertFalse(res["ok"], res)
        self.assertEqual(self._payments(), [])

    def test_outgoing_word_variants_not_recorded(self):
        for i, extra in enumerate([
            {"transferType": "outgoing"},
            {"transferType": "money_out"},
            {"type": "money-out"},
            {"direction": "outbound"},
        ]):
            with self.subTest(extra=extra):
                payload = {"id": f"O62-{i}", "content": self.invoice["code"],
                           "transferAmount": 100000}
                payload.update(extra)
                self.assertFalse(self._webhook(payload)["ok"])
        self.assertEqual(self._payments(), [])

    def test_poll_amount_out_item_not_recorded(self):
        res = self._poll([{"id": "OP62", "amount_out": 100000,
                           "transferAmount": 100000,
                           "transaction_content": self.invoice["code"]}])
        self.assertFalse(res["paid"], res)
        self.assertEqual(self._payments(), [])


class DedupTest(_Base):
    def test_same_ref_other_invoice_not_double_counted(self):
        other = services.create_member(
            self.conn, {"full_name": "QR Khác", "phone": "0900006202"})
        services.create_subscription(
            self.conn, {"member_id": other["id"], "plan_id": self.plan["id"]})
        inv2 = services.list_invoices(self.conn, other["id"])[0]
        self.assertTrue(self._webhook(
            {"id": "SAME62", "content": self.invoice["code"],
             "transferAmount": 100000})["ok"])
        res = self._webhook({"id": "SAME62", "content": inv2["code"],
                             "transferAmount": 100000})
        self.assertTrue(res.get("duplicate"), res)
        self.assertEqual([p[0] for p in self._payments()], [self.invoice["id"]])

    def test_manual_note_cannot_spoof_sepay_note(self):
        admin_id = self.conn.execute(
            "SELECT id FROM users WHERE username = 'admin'").fetchone()[0]
        for note in ("SePay #REAL62", "SePay", "SePay 2026-12-09 10:00:00"):
            with self.subTest(note=note):
                with self.assertRaises(services.GymError):
                    services.record_payment(
                        self.conn,
                        {"invoice_id": self.invoice["id"], "amount_vnd": 1000,
                         "method": "cash", "note": note},
                        received_by=admin_id)
        # Khoản SePay thật sau đó vẫn ghi được.
        res = self._webhook({"id": "REAL62", "content": self.invoice["code"],
                             "transferAmount": 100000})
        self.assertTrue(res["ok"], res)
        self.assertEqual([p[1] for p in self._payments()], [100000])

    def test_ref_leading_zeros_cross_channel_not_double(self):
        self._poll([{"id": "00123", "amount_in": 100000,
                     "transaction_content": self.invoice["code"]}])
        res = self._webhook({"id": 123, "content": self.invoice["code"],
                             "transferAmount": 100000})
        self.assertTrue(res.get("duplicate"), res)
        self.assertEqual([p[1] for p in self._payments()], [100000])


class QrUrlTest(_Base):
    def test_legacy_junk_settings_no_qr_url(self):
        self.conn.execute(
            "UPDATE app_settings SET value = ? WHERE key = 'vietqr_bank'",
            ("MB/../../evil?x=1#",))
        self.conn.execute(
            "UPDATE app_settings SET value = ? WHERE key = 'vietqr_account'",
            ("123 456&amount=1",))
        self.conn.commit()
        self.assertIsNone(services.vietqr_url(self.conn, self.invoice, 100000))

    def test_account_name_del_char_rejected(self):
        with self.assertRaises(services.GymError):
            services.update_vietqr_settings(
                self.conn, {"account_name": "CLUB\x7fGYM"})


class PollEnvelopeTest(_Base):
    def test_error_envelope_variants_raise(self):
        item = {"id": "E62", "amount_in": 100000,
                "transaction_content": self.invoice["code"]}
        for payload in [
            {"ok": False, "data": [item]},
            {"error": "bad key", "data": [item]},
            {"code": 401, "data": [item]},
            {"status": 401, "data": [item]},
            {"resultCode": 401, "data": [item]},
        ]:
            with self.subTest(payload={k: v for k, v in payload.items() if k != "data"}):
                with self.assertRaises(services.GymError):
                    self._poll_raw(payload)
        self.assertEqual(self._payments(), [])

    def test_success_envelope_variants_still_record(self):
        for i, head in enumerate([
            {"success": True}, {"success": 1}, {"ok": True},
            {"error": None}, {"code": 200}, {"code": "SUCCESS"},
            {"status": 200}, {"resultCode": 0},
        ]):
            with self.subTest(head=head):
                payload = dict(head)
                payload["data"] = [{
                    "id": f"S62-{i}", "amount_in": 10000,
                    "transaction_content": self.invoice["code"]}]
                res = self._poll_raw(payload)
                self.assertTrue(res["paid"], res)
        self.assertEqual(len(self._payments()), 8)

    def test_items_under_results_key(self):
        res = self._poll_raw({"results": [{
            "id": "R62", "amount_in": 100000,
            "transaction_content": self.invoice["code"]}]})
        self.assertTrue(res["paid"], res)
        self.assertEqual([p[1] for p in self._payments()], [100000])

    def test_amount_in_empty_or_junk_falls_back(self):
        for i, amount_in in enumerate(["", None, "abc"]):
            with self.subTest(amount_in=amount_in):
                res = self._poll([{
                    "id": f"F62-{i}", "amount_in": amount_in,
                    "transferAmount": 100000,
                    "transaction_content": self.invoice["code"]}])
                self.assertTrue(res["paid"], res)
        self.assertEqual([p[1] for p in self._payments()], [100000] * 3)

    def test_amount_in_explicit_zero_still_blocks(self):
        res = self._poll([{"id": "Z62", "amount_in": 0,
                           "transferAmount": 100000,
                           "transaction_content": self.invoice["code"]}])
        self.assertFalse(res["paid"], res)
        self.assertEqual(self._payments(), [])

    def test_junk_date_does_not_shadow_valid_date(self):
        res = self._poll([{
            "amount_in": 100000, "transaction_content": self.invoice["code"],
            "transaction_date": "garbage",
            "transactionDate": "2026-12-09 10:00:00"}])
        self.assertTrue(res["paid"], res)
        self.assertEqual(self._payments()[0][2], "SePay 2026-12-09 10:00:00")


class WebhookFieldsTest(_Base):
    def test_ref_and_content_field_variants(self):
        cases = [
            {"referenceNumber": "RN62", "content": self.invoice["code"],
             "transferAmount": 10000},
            {"transaction_id": "TID62", "content": self.invoice["code"],
             "transferAmount": 10000},
            {"id": "TC62", "transfer_content": self.invoice["code"],
             "transferAmount": 10000},
            {"id": "MM62", "memo": self.invoice["code"],
             "transferAmount": 10000},
            {"data": {"id": "DT62", "content": self.invoice["code"],
                      "transferAmount": 10000}},
        ]
        for payload in cases:
            with self.subTest(keys=list(payload)):
                res = self._webhook(payload)
                self.assertTrue(res["ok"], res)
        notes = [p[2] for p in self._payments()]
        self.assertIn("SePay #RN62", notes)
        self.assertIn("SePay #TID62", notes)
        self.assertEqual(len(notes), 5)

    def test_date_field_variants_and_junk_shadow(self):
        res = self._webhook({
            "content": self.invoice["code"], "transferAmount": 100000,
            "transactionDate": "garbage", "created_at": "2026-12-09 11:00:00"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(self._payments()[0][2], "SePay 2026-12-09 11:00:00")


class ParseStrictTest(_Base):
    def test_amount_parse_strict(self):
        for raw in ["1e6", "300_000", "300000.9", 300000.9, "٣٠٠٠٠٠"]:
            with self.subTest(raw=raw):
                self.assertEqual(services._sepay_amount_value(raw), 0)
        self.assertEqual(services._sepay_amount_value("300.000"), 300000)
        self.assertEqual(services._sepay_amount_value(300000.0), 300000)

    def test_codes_ascii_digits_only(self):
        self.assertEqual(services._sepay_codes("HD٠٠٠٠٠١"), [])
        self.assertEqual(services._sepay_codes("HD000001"), ["HD000001"])

    def test_tx_date_requires_time_and_sane_year(self):
        self.assertEqual(services._sepay_tx_date("2026-12-09"), "")
        self.assertEqual(services._sepay_tx_date("0001-01-01 10:00:00"), "")
        self.assertEqual(services._sepay_tx_date("9999-12-31 10:00:00"), "")
        self.assertEqual(
            services._sepay_tx_date("2026-12-09 10:00:00"),
            "2026-12-09 10:00:00")


class WebhookPublicHostHttpTest(unittest.TestCase):
    """SePay gọi webhook từ internet qua tunnel/tên miền công cộng:
    Host công cộng không được chặn đường webhook có token, nhưng các
    đường còn lại vẫn chặn DNS rebinding như vòng 57."""
    PORT = 8798

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        db_path = Path(cls.tmp.name) / "http62.db"
        conn = init_db(db_path)
        plan = services.create_plan(
            conn, {"name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        member = services.create_member(
            conn, {"full_name": "Hook 62", "phone": "0900006299"})
        services.create_subscription(
            conn, {"member_id": member["id"], "plan_id": plan["id"]})
        cls.invoice = services.list_invoices(conn, member["id"])[0]
        services.update_vietqr_settings(
            conn, {"bank": "MB", "account": "123456789",
                   "account_name": "CLUB GYM", "sepay_token": "tok62"})
        conn.close()
        env = dict(os.environ, QLGYM_DB=str(db_path))
        cls.proc = subprocess.Popen(
            [sys.executable, "run.py", "--port", str(cls.PORT), "--no-browser"],
            cwd=str(APP_DIR), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.PORT}/", timeout=1)
                break
            except Exception:
                time.sleep(0.3)
        else:
            raise RuntimeError("không khởi động được server test vòng 62")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def _request(self, method, path, body=None, headers=None):
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.PORT}{path}", data=data, headers=h,
            method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode(errors="replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors="replace")

    def test_webhook_public_host_with_token_records(self):
        status, body = self._request(
            "POST", "/api/webhooks/sepay",
            body={"id": "WH62", "content": self.invoice["code"],
                  "transferAmount": 100000, "transferType": "in"},
            headers={"Host": "gym.example.com", "X-Webhook-Token": "tok62"})
        self.assertEqual(status, 200, body)
        self.assertTrue(json.loads(body)["ok"], body)

    def test_webhook_public_host_wrong_token_and_other_paths_blocked(self):
        status, _ = self._request(
            "POST", "/api/webhooks/sepay",
            body={"id": "WH62B", "content": self.invoice["code"],
                  "transferAmount": 100000},
            headers={"Host": "gym.example.com", "X-Webhook-Token": "sai"})
        self.assertNotEqual(status, 200)
        status, _ = self._request(
            "GET", "/api/members", headers={"Host": "gym.example.com"})
        self.assertEqual(status, 403)


if __name__ == "__main__":
    unittest.main()
