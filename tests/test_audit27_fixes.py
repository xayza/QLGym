"""Vòng 27: đăng nhập/phân quyền/bảo mật API.

- PT không xem tiền nhưng chuông thông báo lộ công nợ, danh sách PT lộ
  hoa hồng, lịch PT lộ giá/hoa hồng, cài đặt lộ số tài khoản + App key
  DAHAHI, tổng quan lộ giá sản phẩm sắp hết hàng.
- Nhân viên GET /api/expenses xem được chi phí (ghi đã bị chặn từ trước,
  giao diện không dùng route này — chi phí lấy qua báo cáo).
- Nhân viên xóa phiếu thu / hủy đơn bán qua API (giao diện không có nút,
  xóa chi phí thì chỉ admin): thu tiền mặt rồi xóa phiếu là mất dấu.
- CSV xuất ra chứa ô bắt đầu bằng =,+,-,@ nguyên văn: mở bằng Excel là
  chạy công thức (CSV formula injection) từ tên hội viên/ghi chú.
- Đăng nhập tên khổng lồ ghi nguyên văn vào nhật ký (100KB/dòng), bảng
  đếm lần sai phình vô hạn theo tên bịa.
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

from app import services
from app.db import init_db

APP_DIR = Path(__file__).resolve().parent.parent


class LoginAbuseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "login27.db")

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_huge_username_not_written_to_audit_log(self):
        with self.assertRaises(services.GymError):
            services.authenticate(self.conn, "x" * 100_000, "sai-mat-khau")
        rows = self.conn.execute("SELECT detail FROM audit_logs").fetchall()
        for row in rows:
            self.assertLess(len(row["detail"] or ""), 500)

    def test_login_failure_table_does_not_grow_unbounded(self):
        services._login_failures.clear()
        for i in range(6000):
            services._login_failures[f"bia{i}"] = [time.time() - 10_000]
        with self.assertRaises(services.GymError):
            services.authenticate(self.conn, "admin", "sai-mat-khau")
        self.assertLess(len(services._login_failures), 1000)


class PermissionHttpTest(unittest.TestCase):
    PORT = 8777

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmp.name) / "http27.db"
        env = dict(os.environ)
        env["QLGYM_DB"] = str(cls.db_path)
        cls.proc = subprocess.Popen(
            [sys.executable, "run.py", "--port", str(cls.PORT), "--no-browser"],
            cwd=str(APP_DIR), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.PORT}/", timeout=1)
                break
            except Exception:
                time.sleep(0.3)
        else:
            raise RuntimeError("không khởi động được server test vòng 27")
        cls.admin = cls._login("admin", "admin123")
        for username, role in (("nv27http", "staff"), ("pt27http", "trainer")):
            status, _ = cls._request(
                "POST", "/api/users", token=cls.admin,
                body={"username": username, "password": "matkhau123", "role": role},
            )
            assert status == 200, username
        cls.staff = cls._login("nv27http", "matkhau123")
        cls.trainer = cls._login("pt27http", "matkhau123")
        # Hội viên tên công thức Excel, còn nợ; PT + lịch PT có giá; sản phẩm sắp hết.
        _, body = cls._request("POST", "/api/members", token=cls.admin, body={
            "full_name": "=2+5+cmd|' /C calc'!A0", "phone": "0901002799"})
        cls.member = json.loads(body)
        _, body = cls._request("POST", "/api/plans", token=cls.admin,
                               body={"duration_months": 12, "price_vnd": 300000})
        plan = json.loads(body)
        cls._request("POST", "/api/subscriptions", token=cls.admin,
                     body={"member_id": cls.member["id"], "plan_id": plan["id"]})
        _, body = cls._request("POST", "/api/trainers", token=cls.admin,
                               body={"full_name": "PT Khác", "commission_percent": 30})
        trainer = json.loads(body)
        cls._request("POST", "/api/pt-sessions", token=cls.admin, body={
            "trainer_id": trainer["id"], "member_id": cls.member["id"],
            "scheduled_at": (time.strftime("%Y-%m-%d", time.localtime(time.time() + 30 * 86400)) + " 18:00"), "price_vnd": 500000})
        cls._request("POST", "/api/products", token=cls.admin,
                     body={"name": "Nước", "price_vnd": 10000, "stock": 2})
        cls._request("PUT", "/api/settings/vietqr", token=cls.admin, body={
            "bank": "MB", "account": "0123456789", "account_name": "GYM",
            "sepay_token": "SECRET27"})
        cls._request("PUT", "/api/settings/dahahi", token=cls.admin, body={
            "domain": "x.local", "app_key": "APPKEY27", "secret_key": "DAHSECRET27",
            "device_code": "DEV1"})

    @classmethod
    def tearDownClass(cls) -> None:
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    @classmethod
    def _request(cls, method, path, token=None, body=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{cls.PORT}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {token}"} if token else {})},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")

    @classmethod
    def _login(cls, username, password):
        status, body = cls._request(
            "POST", "/api/login", body={"username": username, "password": password})
        assert status == 200, (username, body)
        return json.loads(body)["token"]

    def test_trainer_notifications_hide_debt_and_stock(self):
        status, body = self._request("GET", "/api/notifications", token=self.trainer)
        self.assertEqual(status, 200)
        self.assertNotIn("còn nợ", body)
        self.assertNotIn("300.000", body)
        kinds = {item["kind"] for item in json.loads(body)}
        self.assertNotIn("debt", kinds)
        self.assertNotIn("stock", kinds)
        # Nhân viên vẫn thấy công nợ trên chuông để thu tiền.
        _, staff_body = self._request("GET", "/api/notifications", token=self.staff)
        self.assertIn("còn nợ", staff_body)

    def test_trainer_trainers_and_pt_sessions_hide_money(self):
        _, body = self._request("GET", "/api/trainers", token=self.trainer)
        for row in json.loads(body):
            self.assertEqual(row.get("commission_percent") or 0, 0)
            self.assertEqual(row.get("commission_total_vnd") or 0, 0)
        _, body = self._request("GET", "/api/pt-sessions", token=self.trainer)
        self.assertTrue(json.loads(body))
        for row in json.loads(body):
            self.assertEqual(row.get("price_vnd") or 0, 0)
            self.assertEqual(row.get("commission_vnd") or 0, 0)
        # Nhân viên/admin vẫn thấy giá và hoa hồng.
        _, body = self._request("GET", "/api/pt-sessions", token=self.staff)
        self.assertEqual(json.loads(body)[0]["price_vnd"], 500000)

    def test_trainer_settings_hide_account_and_app_key(self):
        _, body = self._request("GET", "/api/settings/vietqr", token=self.trainer)
        self.assertNotIn("0123456789", body)
        self.assertNotIn("SECRET27", body)
        _, body = self._request("GET", "/api/settings/dahahi", token=self.trainer)
        self.assertNotIn("APPKEY27", body)
        self.assertNotIn("DAHSECRET27", body)
        # Nhân viên vẫn xem được cài đặt như trước (chỉ admin sửa).
        _, body = self._request("GET", "/api/settings/vietqr", token=self.staff)
        self.assertIn("0123456789", body)

    def test_trainer_dashboard_low_stock_hides_price(self):
        _, body = self._request("GET", "/api/dashboard", token=self.trainer)
        data = json.loads(body)
        for product in data.get("low_stock_products", []):
            self.assertEqual(product.get("price_vnd") or 0, 0)

    def test_staff_cannot_list_expenses(self):
        self.assertEqual(self._request("GET", "/api/expenses", token=self.staff)[0], 401)
        self.assertEqual(self._request("GET", "/api/expenses", token=self.trainer)[0], 401)
        self.assertEqual(self._request("GET", "/api/expenses", token=self.admin)[0], 200)

    def test_staff_cannot_delete_payment_or_cancel_sale(self):
        _, body = self._request("GET", "/api/invoices", token=self.admin)
        invoice = json.loads(body)[0]
        status, body = self._request("POST", "/api/payments", token=self.staff, body={
            "invoice_id": invoice["id"], "amount_vnd": 100000, "method": "cash"})
        self.assertEqual(status, 200)
        payment = json.loads(body)
        self.assertEqual(
            self._request("DELETE", f"/api/payments/{payment['id']}", token=self.staff)[0], 401)
        self.assertEqual(
            self._request("DELETE", f"/api/payments/{payment['id']}", token=self.admin)[0], 200)
        _, body = self._request("GET", "/api/products", token=self.admin)
        product = json.loads(body)[0]
        status, body = self._request("POST", "/api/sales", token=self.staff,
                                     body={"product_id": product["id"], "quantity": 1})
        self.assertEqual(status, 200)
        sale = json.loads(body)
        self.assertEqual(
            self._request("DELETE", f"/api/sales/{sale['id']}", token=self.staff)[0], 401)
        self.assertEqual(
            self._request("DELETE", f"/api/sales/{sale['id']}", token=self.admin)[0], 200)

    def test_csv_formula_injection_neutralized(self):
        status, body = self._request(
            "GET", "/api/reports/export?kind=members", token=self.staff)
        self.assertEqual(status, 200)
        self.assertNotIn(",=2+5", body)
        self.assertIn("'=2+5", body)

    def test_anon_and_garbage_token_blocked_everywhere(self):
        for path in ("/api/dashboard", "/api/members", "/api/notifications",
                     "/api/trainers", "/api/settings/vietqr", "/api/settings/dahahi",
                     "/api/expenses", "/api/data/health", "/api/backup"):
            self.assertEqual(self._request("GET", path)[0], 401, path)
            self.assertEqual(self._request("GET", path, token="rac-token")[0], 401, path)
        self.assertEqual(self._request("POST", "/api/shutdown", token=self.trainer, body={})[0], 401)
        for path in ("../app/server.py", "%2e%2e/app/server.py", "..%2fapp%2fserver.py"):
            status, body = self._request("GET", f"/{path}", token=self.admin)
            self.assertEqual(status, 404, path)
            self.assertNotIn("QLGymHandler", body)


if __name__ == "__main__":
    unittest.main()
