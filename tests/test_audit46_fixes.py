"""Vòng 46: tìm kiếm/lọc/xuất CSV/cài đặt/nhật ký sâu.

Lỗi tái hiện trước khi sửa:
- Tìm hội viên nhiều từ bỏ từ đệm/đảo thứ tự ("nguyen duc", "van nguyen")
  không ra ai; tìm theo mã mặt đã đăng ký và email cũng không ra, ở cả
  danh sách hội viên lẫn lịch sử ra vào.
- Xuất CSV ra vào bị cắt ở 300 dòng mới nhất (dùng chung giới hạn hiển thị
  của list_checkins); xuất khi chưa có dữ liệu thì file chỉ có BOM, không
  có dòng tiêu đề cột.
- Lọc lịch sử ra vào theo ngày rác im lặng trả rỗng như không có lượt nào
  (cùng loại lỗi lọc chi phí vòng 38); list_audit_logs limit rác vỡ
  IntegrityError thô, limit âm lấy toàn bộ nhật ký.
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
from pathlib import Path

from app import services
from app.db import init_db

APP_DIR = Path(__file__).resolve().parent.parent


class SearchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "s46.db")
        self.duc = services.create_member(self.conn, {
            "full_name": "Nguyễn Văn Đức", "phone": "0901234567",
            "email": "duc@example.com",
        })
        self.hong = services.create_member(self.conn, {
            "full_name": "Trần Thị Hồng", "phone": "0912345678",
        })
        services.set_member_face_code(
            self.conn, self.duc["id"], {"external_member_id": "FACE777"})
        plan = services.create_plan(self.conn, {
            "name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        services.create_subscription(self.conn, {
            "member_id": self.duc["id"], "plan_id": plan["id"],
            "promotion_id": None})
        services.check_in(self.conn, {"member_id": self.duc["id"]})

    def tearDown(self):
        self.conn.close(); self.tmp.cleanup()

    def test_member_search_tokens_face_code_and_email(self):
        for query in ("nguyen duc", "van nguyen", "duc nguyen",
                      "FACE777", "face777", "duc@example"):
            with self.subTest(query=query):
                found = [m["id"] for m in services.list_members(self.conn, query)]
                self.assertEqual(found, [self.duc["id"]])
        # Từ không khớp hết thì không ra người gần giống.
        self.assertEqual(services.list_members(self.conn, "nguyen hong"), [])
        # Tìm cũ vẫn đúng: không dấu, SĐT +84, mã hội viên.
        self.assertEqual(
            [m["id"] for m in services.list_members(self.conn, "hong")],
            [self.hong["id"]])
        self.assertEqual(
            [m["id"] for m in services.list_members(self.conn, "+84 901 234 567")],
            [self.duc["id"]])

    def test_checkin_search_tokens_face_code_and_email(self):
        for query in ("nguyen duc", "FACE777", "duc@example"):
            with self.subTest(query=query):
                rows = services.list_checkins(self.conn, query)
                self.assertEqual([r["member_id"] for r in rows], [self.duc["id"]])

    def test_checkin_day_filter_garbage_is_an_error(self):
        # 09/12/2026 là ngày Việt hợp lệ từ vòng 145, không còn rác.
        for day in ("garbage", "2026-02-30"):
            with self.subTest(day=day):
                with self.assertRaises(services.GymError):
                    services.list_checkins(self.conn, "", day)

    def test_vietqr_configured_flag_without_leaking_account_to_trainer(self):
        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "0123456789", "account_name": "NGUYEN VAN A"})
        trainer = services.get_vietqr_settings(self.conn, for_role="trainer")
        self.assertEqual(trainer["account"], "")
        self.assertTrue(trainer["configured"])

    def test_audit_log_limit_garbage_and_negative(self):
        services.audit(self.conn, None, "check_in", "thử")
        self.conn.commit()
        for limit in ("abc", -1, 0, True, 10 ** 30):
            with self.subTest(limit=limit):
                with self.assertRaises(services.GymError):
                    services.list_audit_logs(self.conn, limit=limit)
        self.assertEqual(len(services.list_audit_logs(self.conn, limit=1)), 1)


class CsvExportHttpTest(unittest.TestCase):
    PORT = 8796

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmp.name) / "http46.db"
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
            raise RuntimeError("không khởi động được server test vòng 46")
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

    def test_01_empty_csv_exports_still_have_header(self):
        for kind in ("members", "payments", "checkins", "subscriptions"):
            with self.subTest(kind=kind):
                status, body = self._request(
                    "GET", f"/api/reports/export?kind={kind}", token=self.admin)
                self.assertEqual(status, 200)
                text = body.decode("utf-8-sig")
                lines = [line for line in text.splitlines() if line.strip()]
                self.assertEqual(len(lines), 1, text)
                self.assertIn(",", lines[0])

    def test_02_checkin_csv_export_not_truncated_at_300(self):
        status, body = self._request("POST", "/api/members", token=self.admin, body={
            "full_name": "Hội viên CSV", "phone": "0909999888"})
        self.assertEqual(status, 200, body)
        member_id = json.loads(body)["id"]
        conn = sqlite3.connect(self.db_path)
        try:
            conn.executemany(
                "INSERT INTO checkins(member_id, checkin_at, result) VALUES (?, ?, 'accepted')",
                [(member_id, f"2026-01-{(i % 28) + 1:02d} 01:00:00") for i in range(305)])
            conn.commit()
        finally:
            conn.close()
        status, body = self._request(
            "GET", "/api/reports/export?kind=checkins", token=self.admin)
        self.assertEqual(status, 200)
        lines = [line for line in body.decode("utf-8-sig").splitlines() if line.strip()]
        self.assertEqual(len(lines), 306)  # tiêu đề + 305 lượt


if __name__ == "__main__":
    unittest.main()
