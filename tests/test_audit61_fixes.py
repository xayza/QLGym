"""Vòng 61: tìm kiếm/lọc/xuất CSV/cài đặt/nhật ký sâu lần hai.

Lỗi tái hiện trước khi sửa:
- Tìm "0901234567 hong" vẫn ra Đức: mệnh đề SĐT trong SQL khớp một mình
  bất kể các từ còn lại không khớp; dấu câu dính vào từ ("nguyen, duc",
  "nguyen-duc") cũng không ra người.
- CSV payments/subscriptions xuất giờ UTC thô trong khi CSV checkins đã
  đổi giờ địa phương: thanh toán 00:30 giờ VN hiện 17:30 hôm trước.
- Cài đặt DAHAHI nhận URL chứa user:password/query token, domain nguyên
  văn ghi vào nhật ký và trả cho nhân viên/PT; cổng 99999 cũng lưu.
- Route /api/expenses bỏ qua ?from=&to=, /api/audit-logs bỏ qua ?limit=.
- CSV formula bắt đầu bằng khoảng trắng không ngắt (NBSP)/zero-width
  trước dấu = không được trung hòa.
- Không có cách xóa Secret Key DAHAHI/mã SePay đã lưu (gửi rỗng = giữ).
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from app import services
from app.db import init_db

APP_DIR = Path(__file__).resolve().parent.parent


class SearchPhoneClauseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "s61.db")
        self.duc = services.create_member(self.conn, {
            "full_name": "Nguyễn Văn Đức", "phone": "0901234567",
            "email": "duc@example.com"})
        self.hong = services.create_member(self.conn, {
            "full_name": "Trần Thị Hồng", "phone": "0912345678"})
        plan = services.create_plan(self.conn, {
            "name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        for member in (self.duc, self.hong):
            services.create_subscription(self.conn, {
                "member_id": member["id"], "plan_id": plan["id"],
                "promotion_id": None})
            services.check_in(self.conn, {"member_id": member["id"]})

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_phone_token_does_not_override_other_tokens(self):
        for query in ("0901234567 hong", "duc 0912", "nguyen 0912345678"):
            with self.subTest(query=query):
                self.assertEqual(services.list_members(self.conn, query), [])
                self.assertEqual(services.list_checkins(self.conn, query), [])

    def test_search_punctuation_between_tokens(self):
        for query in ("nguyen, duc", "nguyen. duc", "nguyen-duc",
                      "nguyen/duc", "duc@example.com,"):
            with self.subTest(query=query):
                found = [m["id"] for m in services.list_members(self.conn, query)]
                self.assertEqual(found, [self.duc["id"]])
        # Tìm cũ vẫn đúng.
        self.assertEqual(
            [m["id"] for m in services.list_members(self.conn, "+84 901 234 567")],
            [self.duc["id"]])


class SettingsUrlAndClearSecretTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "set61.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_dahahi_url_with_credentials_or_bad_port_rejected(self):
        for domain in ("https://user:secretpass@example.com",
                       "https://example.com/path?token=abc123",
                       "example.com?token=abc123",
                       "https://example.com:99999",
                       "https://example.com:abc"):
            with self.subTest(domain=domain):
                with self.assertRaises(services.GymError):
                    services.update_dahahi_settings(self.conn, {"domain": domain})
        # Domain thường vẫn lưu, nhật ký không chứa đường dẫn/query.
        services.update_dahahi_settings(
            self.conn, {"domain": "https://dahahi.example.com/app"})
        detail = services.list_audit_logs(self.conn, limit=1)[0]["detail"]
        self.assertIn("dahahi.example.com", detail)
        self.assertNotIn("/app", detail)

    def test_clear_saved_secrets_with_explicit_null(self):
        services.update_dahahi_settings(self.conn, {
            "domain": "https://example.com", "secret_key": "abc123"})
        self.assertTrue(services.get_dahahi_settings(self.conn)["secret_set"])
        # Chuỗi rỗng = giữ nguyên (form để trống), null = xóa hẳn.
        services.update_dahahi_settings(self.conn, {"secret_key": ""})
        self.assertTrue(services.get_dahahi_settings(self.conn)["secret_set"])
        services.update_dahahi_settings(self.conn, {"secret_key": None})
        self.assertFalse(services.get_dahahi_settings(self.conn)["secret_set"])

        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "123456", "sepay_token": "tok123"})
        self.assertTrue(services.get_vietqr_settings(self.conn)["sepay_set"])
        services.update_vietqr_settings(self.conn, {"sepay_token": ""})
        self.assertTrue(services.get_vietqr_settings(self.conn)["sepay_set"])
        services.update_vietqr_settings(self.conn, {"sepay_token": None})
        self.assertFalse(services.get_vietqr_settings(self.conn)["sepay_set"])


class CsvAndFilterHttpTest(unittest.TestCase):
    PORT = 8797

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmp.name) / "http61.db"
        env = dict(os.environ, QLGYM_DB=str(cls.db_path))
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
            raise RuntimeError("không khởi động được server test vòng 61")
        cls.admin = cls._login("admin", "admin123")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    @classmethod
    def _request(cls, method, path, token=None, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{cls.PORT}{path}", data=data, method=method,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {token}"} if token else {})})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    @classmethod
    def _login(cls, username, password):
        status, body = cls._request(
            "POST", "/api/login", body={"username": username, "password": password})
        assert status == 200, body
        return json.loads(body)["token"]

    def test_01_csv_times_are_local_and_formula_variants_neutralized(self):
        status, body = self._request("POST", "/api/members", token=self.admin, body={
            "full_name": "Formula61", "phone": "0909999777"})
        self.assertEqual(status, 200, body)
        member_id = json.loads(body)["id"]
        status, body = self._request("POST", "/api/plans", token=self.admin, body={
            "name": "1 tháng 61", "price_vnd": 300000, "duration_months": 1})
        self.assertEqual(status, 200, body)
        plan_id = json.loads(body)["id"]
        status, body = self._request(
            "POST", "/api/subscriptions", token=self.admin, body={
                "member_id": member_id, "plan_id": plan_id, "promotion_id": None})
        self.assertEqual(status, 200, body)
        conn = sqlite3.connect(self.db_path)
        try:
            invoice_id = conn.execute(
                "SELECT id FROM invoices WHERE member_id = ?", (member_id,)
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
                " VALUES (?, 100000, 'cash', '2026-12-08 17:30:00')", (invoice_id,))
            conn.execute(
                "UPDATE subscriptions SET created_at = '2026-12-08 17:30:00'"
                " WHERE member_id = ?", (member_id,))
            # Tên vô hình đời cũ (vòng 80 chặn nhập mới, vòng 95 chuẩn
            # hóa khi mở DB): CSV vẫn phải thoát formula còn lại.
            conn.execute(
                "UPDATE members SET full_name = ? WHERE id = ?",
                ("\u200b=2+5", member_id))
            conn.commit()
        finally:
            conn.close()
        expected_local = datetime(2026, 12, 8, 17, 30, tzinfo=timezone.utc) \
            .astimezone().strftime("%Y-%m-%d %H:%M:%S")
        for kind in ("payments", "subscriptions"):
            with self.subTest(kind=kind):
                status, body = self._request(
                    "GET", f"/api/reports/export?kind={kind}", token=self.admin)
                self.assertEqual(status, 200)
                text = body.decode("utf-8-sig")
                self.assertIn(expected_local, text)
                if expected_local != "2026-12-08 17:30:00":
                    self.assertNotIn("2026-12-08 17:30:00", text)
        status, body = self._request(
            "GET", "/api/reports/export?kind=members", token=self.admin)
        self.assertEqual(status, 200)
        text = body.decode("utf-8-sig")
        self.assertNotIn(",=2+5", text)
        self.assertIn("'=2+5", text)

    def test_02_expenses_and_audit_log_query_filters_apply(self):
        for spent_on, category in (("2026-01-15", "Điện tháng 1"),
                                   ("2026-02-15", "Điện tháng 2")):
            status, body = self._request("POST", "/api/expenses", token=self.admin, body={
                "spent_on": spent_on, "category": category,
                "amount_vnd": 100000, "note": ""})
            self.assertEqual(status, 200, body)
        status, body = self._request(
            "GET", "/api/expenses?from=2026-02-01&to=2026-02-28", token=self.admin)
        self.assertEqual(status, 200, body)
        rows = json.loads(body)
        self.assertEqual([r["category"] for r in rows], ["Điện tháng 2"])
        status, body = self._request(
            "GET", "/api/expenses?from=garbage", token=self.admin)
        self.assertEqual(status, 400, body)

        status, body = self._request(
            "GET", "/api/audit-logs?limit=1", token=self.admin)
        self.assertEqual(status, 200, body)
        self.assertEqual(len(json.loads(body)), 1)
        status, body = self._request(
            "GET", "/api/audit-logs?limit=abc", token=self.admin)
        self.assertEqual(status, 400, body)


if __name__ == "__main__":
    unittest.main()
