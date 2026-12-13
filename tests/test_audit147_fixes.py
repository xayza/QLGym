"""Vòng rà soát 147 — phân quyền/tài khoản sâu lần tám.

EW1 Khóa payload tài khoản biến thể (userName/fullName/isActive/
    expectedVersion/newPassword, đăng nhập userName/passWord) bị bỏ
    qua lặng lẽ: tạo tài khoản tưởng đã khóa mà vẫn đang dùng, sửa
    mật khẩu báo xong mà mật khẩu cũ vẫn vào, form cũ lọt khóa lạc
    quan ghi đè vai trò/trạng thái.
EW2 is_active tài khoản dạng 'enabled'/'active'/chữ số Ả Rập bị coi
    đã khóa ở runtime lẫn migration mở DB, lệch giao diện legacyBool
    và _bool_value đường nhập mới.
EW3 Họ tên tài khoản khoảng trắng thừa bị chặn oan, họ tên cũ
    ligature nở qua trần gửi lại nguyên văn bị chặn không sửa được
    vai trò/trạng thái; tên đăng nhập cũ có khoảng trắng gửi lại
    nguyên văn cũng bị chặn dù không đổi tên.
EW4 Cột thừa đời cũ trong audit_logs/face_events (legacy_secret)
    lọt nguyên văn qua API nhật ký/poll quét mặt vì SELECT *.
EW5 Authorization Bearer ngăn bằng tab bị coi chưa đăng nhập;
    cookie qlgym_token trùng (một tốt một hỏng) lấy cái hỏng cuối
    nên ảnh mặt 401 dù phiên còn tốt.
EW6 JS vai trò chèn ký tự vô hình (ad\\u200bmin/train\\u200ber) bị
    coi vai trò lạ lệch server, user lưu trình duyệt username/họ
    tên dạng số bị đá phiên (harness JS riêng).
"""
from __future__ import annotations

import http.client
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server, services
from app.db import hash_password, init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "audit147.db"
        self.conn = init_db(self.path)
        self._tokens = dict(server.TOKENS)
        services._login_failures.clear()
        services._login_lockout_reported.clear()

    def tearDown(self) -> None:
        server.TOKENS.clear()
        server.TOKENS.update(self._tokens)
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        try:
            self.conn.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def variant(self, sql, params=()):
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(sql, params)
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")


class PayloadVariantTest(_Base):
    def test_create_update_user_variant_keys(self):
        created = services.create_user(self.conn, {
            "userName": "nv147", "passWord": "secret1",
            "fullName": "Nhân Viên", "role": "staff",
            "isActive": False}, user_id=1)
        self.assertEqual(created["full_name"], "Nhân Viên")
        self.assertEqual(created["is_active"], 0)
        with self.assertRaises(services.GymError):
            services.authenticate(self.conn, "nv147", "secret1")

        updated = services.update_user(self.conn, created["id"], {
            "fullName": "Tên Mới", "isActive": True,
            "newPassword": "secret2",
            "expectedVersion": created["version"]}, user_id=1)
        self.assertEqual(updated["full_name"], "Tên Mới")
        self.assertEqual(updated["is_active"], 1)
        self.assertEqual(
            services.authenticate(self.conn, "nv147", "secret2")["id"],
            created["id"])
        with self.assertRaises(services.GymError):
            services.authenticate(self.conn, "nv147", "secret1")

        # Form cũ gửi expectedVersion biến thể vẫn phải bị khóa lạc quan.
        with self.assertRaises(services.GymError):
            services.update_user(self.conn, created["id"], {
                "role": "admin",
                "expectedVersion": created["version"]}, user_id=1)

    def test_login_variant_keys_http(self):
        self.conn.close()
        with mock.patch.dict(os.environ, {"QLGYM_DB": str(self.path)}):
            httpd = server.ThreadingHTTPServer(
                ("127.0.0.1", 0), server.QLGymHandler)
            thread = threading.Thread(
                target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                conn = http.client.HTTPConnection(
                    "127.0.0.1", httpd.server_address[1], timeout=10)
                conn.request(
                    "POST", "/api/login",
                    body=json.dumps({
                        "userName": "admin",
                        "passWord": "admin123"}).encode(),
                    headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                raw = resp.read()
                conn.close()
                self.assertEqual(resp.status, 200, raw)
                self.assertIn("token", json.loads(raw))
            finally:
                httpd.shutdown()
                httpd.server_close()


class ActiveVariantTest(_Base):
    def test_runtime_enabled_active_arabic(self):
        user = services.create_user(self.conn, {
            "username": "nv147b", "password": "secret1",
            "role": "staff", "full_name": "NV",
            "is_active": "٢"}, user_id=1)
        self.assertEqual(user["is_active"], 1)
        for value in ("enabled", "active", "٢", "enabled".encode()):
            with self.subTest(value=value):
                if isinstance(value, bytes):
                    self.variant(
                        "UPDATE users SET is_active = CAST(? AS BLOB)"
                        " WHERE id = ?", (value, user["id"]))
                else:
                    self.variant(
                        "UPDATE users SET is_active = ? WHERE id = ?",
                        (value, user["id"]))
                self.assertEqual(
                    services.authenticate(
                        self.conn, "nv147b", "secret1")["is_active"], 1)
                listed = {
                    item["id"]: item
                    for item in services.list_users(self.conn)}
                self.assertEqual(listed[user["id"]]["is_active"], 1)

    def test_migration_enabled_active_arabic(self):
        self.conn.close()
        path = Path(self.tmp.name) / "old147.db"
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, "
            "password_hash TEXT, full_name TEXT, role TEXT, "
            "is_active TEXT, session_version INTEGER, "
            "version INTEGER, created_at TEXT, updated_at TEXT)")
        rows = [
            (1, "admin147", hash_password("secret1"), "Admin",
             "admin", "enabled", 0, 0,
             "2026-01-01 00:00:00", "2026-01-01 00:00:00"),
            (2, "staff147", hash_password("secret1"), "Staff",
             "staff", "active", 0, 0,
             "2026-01-01 00:00:00", "2026-01-01 00:00:00"),
            (3, "pt147", hash_password("secret1"), "PT",
             "trainer", "٢", 0, 0,
             "2026-01-01 00:00:00", "2026-01-01 00:00:00"),
        ]
        conn.executemany(
            "INSERT INTO users VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows)
        conn.commit()
        conn.close()
        migrated = init_db(path)
        try:
            for username in ("admin147", "staff147", "pt147"):
                self.assertEqual(
                    services.authenticate(
                        migrated, username, "secret1")["is_active"], 1)
        finally:
            migrated.close()

    def test_migration_plan_enabled_not_turned_off(self):
        plan = services.create_plan(self.conn, {
            "name": "1 tháng", "price_vnd": 300000,
            "duration_months": 1}, user_id=1)
        self.variant(
            "UPDATE plans SET is_active = 'enabled' WHERE id = ?",
            (plan["id"],))
        self.conn.close()
        reopened = init_db(self.path)
        try:
            listed = {
                item["id"]: item
                for item in services.list_plans(reopened)}
            self.assertEqual(listed[plan["id"]]["is_active"], 1)
        finally:
            reopened.close()
            self.conn = init_db(self.path)


class NameVariantTest(_Base):
    def test_full_name_whitespace_and_legacy_keep(self):
        created = services.create_user(self.conn, {
            "username": "nv147c", "password": "secret1",
            "role": "staff",
            "full_name": "Nguyễn" + " " * 150 + "Văn"}, user_id=1)
        self.assertEqual(created["full_name"], "Nguyễn Văn")

        legacy_name = "ﬁ" * 60  # NFKC nở thành 120 ký tự
        self.variant(
            "UPDATE users SET full_name = ? WHERE id = ?",
            (legacy_name, created["id"]))
        # Giao diện gửi lại dạng đã nở; admin chỉ đổi vai trò vẫn lưu được.
        updated = services.update_user(self.conn, created["id"], {
            "full_name": "fi" * 60, "role": "trainer"}, user_id=1)
        self.assertEqual(updated["role"], "trainer")
        self.assertEqual(updated["full_name"], "fi" * 60)
        # Họ tên mới thật sự vượt trần vẫn bị chặn.
        with self.assertRaises(services.GymError):
            services.update_user(self.conn, created["id"], {
                "full_name": "x" * 101}, user_id=1)

    def test_legacy_username_sent_back_unchanged(self):
        created = services.create_user(self.conn, {
            "username": "nv147d", "password": "secret1",
            "role": "staff", "full_name": "NV"}, user_id=1)
        self.variant(
            "UPDATE users SET username = 'nv 147 old' WHERE id = ?",
            (created["id"],))
        updated = services.update_user(self.conn, created["id"], {
            "username": "nv 147 old", "full_name": "Tên Khác"},
            user_id=1)
        self.assertEqual(updated["username"], "nv 147 old")
        self.assertEqual(updated["full_name"], "Tên Khác")
        # Tạo mới tên có khoảng trắng vẫn bị chặn.
        with self.assertRaises(services.GymError):
            services.create_user(self.conn, {
                "username": "nv 147 new", "password": "secret1",
                "role": "staff"}, user_id=1)


class ExtraColumnLeakTest(_Base):
    def test_audit_and_face_extra_columns_not_returned(self):
        self.variant(
            "ALTER TABLE audit_logs ADD COLUMN legacy_secret TEXT")
        self.variant(
            "INSERT INTO audit_logs(user_id, action, detail,"
            " legacy_secret) VALUES (1, 'login_success', 'ok',"
            " 'SECRET147')")
        logs = services.list_audit_logs(self.conn)
        self.assertTrue(logs)
        for row in logs:
            self.assertNotIn("legacy_secret", row)
            self.assertNotIn("SECRET147", json.dumps(row))

        self.variant(
            "ALTER TABLE face_events ADD COLUMN legacy_secret TEXT")
        self.variant(
            "INSERT INTO face_events(external_member_id, result,"
            " legacy_secret) VALUES ('HV147', 'rejected', 'SECRET147')")
        events = services.list_face_events(self.conn)
        self.assertTrue(events)
        for row in events:
            self.assertNotIn("legacy_secret", row)
            self.assertNotIn("SECRET147", json.dumps(row))


class TokenVariantTest(_Base):
    def test_bearer_tab_separator(self):
        self.assertEqual(server._bearer_token("Bearer\tabc123"), "abc123")
        self.assertEqual(server._bearer_token("bearer  abc123"), "abc123")
        self.assertEqual(server._bearer_token("Basic abc123"), "")

    def test_duplicate_cookie_tokens(self):
        tokens = server._cookie_tokens(
            "qlgym_token=good147; other=1; qlgym_token=bad147")
        self.assertEqual(tokens, ["good147", "bad147"])


if __name__ == "__main__":
    unittest.main()
