"""Vòng rà soát 132 — phân quyền/tài khoản sâu lần bảy.

EH1 is_active tài khoản dạng chuỗi số '2'/'２'/BLOB/'1.0' bị server
    coi đã khóa trong khi giao diện legacyBool coi đang dùng; quản
    trị viên dự phòng dạng này cũng không được tính khi hạ quyền
    quản trị viên còn lại.
EH2 session_version/version tài khoản âm/rác bị migration mở DB
    reset về 0 (token/form cũ sống lại), sửa tài khoản khi version
    rác ghi lại 1; version nhóm nghìn '1.000' server đọc thành 1/0
    lệch giao diện đọc 1000.
EH3 Cột thừa đời cũ trong users (password_plain/legacy_secret) lọt
    nguyên văn qua list_users/đăng nhập/token/tạo-sửa tài khoản.
EH4 Version cài đặt VietQR/DAHAHI âm/rác reset về 0 rồi ghi lại 1,
    form cũ expected_version=1 ghi đè tài khoản nhận tiền/kết nối
    máy quét vừa sửa.
EH5 JS vai trò lạ trong bảng/form sửa tài khoản mặc định thành
    Nhân viên: admin chỉ sửa họ tên là vô tình nâng quyền PT/lạ lên
    nhân viên (harness JS riêng).
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server, services
from app.db import hash_password, init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "audit132.db"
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


class NumericActiveTest(_Base):
    def test_runtime_numeric_string_active_can_login(self):
        boss = services.create_user(self.conn, {
            "username": "boss132", "password": "secret1",
            "role": "admin", "full_name": "Boss"})
        staff = services.create_user(self.conn, {
            "username": "staff132", "password": "secret1",
            "role": "staff", "full_name": "Staff"})
        self.variant(
            "UPDATE users SET is_active = '２' WHERE id = ?",
            (boss["id"],))
        self.variant(
            "UPDATE users SET is_active = CAST('2' AS BLOB) WHERE id = ?",
            (staff["id"],))

        self.assertEqual(
            services.authenticate(
                self.conn, "boss132", "secret1")["role"], "admin")
        self.assertEqual(
            services.authenticate(
                self.conn, "staff132", "secret1")["is_active"], 1)
        listed = {
            item["id"]: item
            for item in services.list_users(self.conn)}
        self.assertEqual(listed[boss["id"]]["is_active"], 1)
        self.assertEqual(listed[staff["id"]]["is_active"], 1)

        # Boss là quản trị viên dự phòng đang dùng: hạ quyền admin
        # mặc định không bị chặn oan vì is_active dạng '２'.
        demoted = services.update_user(
            self.conn, 1, {"role": "staff"}, user_id=boss["id"])
        self.assertEqual(demoted["role"], "staff")

        self.variant(
            "UPDATE users SET is_active = '１.０' WHERE id = ?",
            (staff["id"],))
        self.assertEqual(
            services.authenticate(
                self.conn, "staff132", "secret1")["id"], staff["id"])

    def test_migration_numeric_string_active(self):
        self.conn.close()
        path = Path(self.tmp.name) / "old132.db"
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, "
            "password_hash TEXT, full_name TEXT, role TEXT, "
            "is_active TEXT, session_version INTEGER, "
            "version INTEGER, created_at TEXT, updated_at TEXT)")
        rows = [
            (1, "admin132", hash_password("secret1"), "Admin",
             "admin", "2", 0, 0,
             "2026-01-01 00:00:00", "2026-01-01 00:00:00"),
            (2, "staff132", hash_password("secret1"), "Staff",
             "staff", "２", 0, 0,
             "2026-01-01 00:00:00", "2026-01-01 00:00:00"),
            (3, "pt132", hash_password("secret1"), "PT",
             "trainer", b"2", 0, 0,
             "2026-01-01 00:00:00", "2026-01-01 00:00:00"),
            (4, "off132", hash_password("secret1"), "Off",
             "staff", "0.5", 0, 0,
             "2026-01-01 00:00:00", "2026-01-01 00:00:00"),
        ]
        conn.executemany(
            "INSERT INTO users VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows)
        conn.commit()
        conn.close()

        self.conn = init_db(path)
        stored = {
            row[0]: int(row[1]) for row in self.conn.execute(
                "SELECT username, is_active FROM users")}
        self.assertEqual(stored, {
            "admin132": 1, "staff132": 1, "pt132": 1, "off132": 0})
        for username in ("admin132", "staff132", "pt132"):
            self.assertEqual(
                services.authenticate(
                    self.conn, username, "secret1")["username"],
                username)


class UserVersionTest(_Base):
    def test_migration_garbage_versions_do_not_revive_token_or_form(self):
        user = services.create_user(self.conn, {
            "username": "staff132v", "password": "secret1",
            "role": "staff", "full_name": "Staff"})
        grouped = services.create_user(self.conn, {
            "username": "staff132g", "password": "secret1",
            "role": "staff", "full_name": "Grouped"})
        services.update_user(
            self.conn, user["id"], {"password": "secret2"}, user_id=1)
        self.variant(
            "UPDATE users SET session_version = -5, version = 'abc' "
            "WHERE id = ?", (user["id"],))
        self.variant(
            "UPDATE users SET session_version = CAST('1.000' AS BLOB), "
            "version = '1.000.000' WHERE id = ?", (grouped["id"],))
        self.conn.close()
        self.conn = init_db(self.path)

        stored = self.conn.execute(
            "SELECT session_version, version FROM users WHERE id = ?",
            (user["id"],)).fetchone()
        self.assertNotIn(stored[0], (0, 1))
        self.assertNotIn(stored[1], (0, 1))
        for old_version in (0, 1):
            token = f"old132-{old_version}"
            server.TOKENS[token] = {
                "user_id": user["id"],
                "session_version": old_version,
                "created_at": time.time()}
            self.assertIsNone(
                server.get_token_user(token, conn=self.conn))
        auth = services.authenticate(self.conn, "staff132v", "secret2")
        self.assertEqual(auth["_session_version"], stored[0])
        with self.assertRaises(services.GymError):
            services.update_user(
                self.conn, user["id"],
                {"full_name": "Form cũ", "expected_version": 1},
                user_id=1)

        grouped_stored = self.conn.execute(
            "SELECT session_version, version FROM users WHERE id = ?",
            (grouped["id"],)).fetchone()
        self.assertEqual(tuple(grouped_stored), (1000, 1000000))
        listed = {
            item["id"]: item
            for item in services.list_users(self.conn)}
        self.assertEqual(listed[grouped["id"]]["version"], 1000000)

    def test_runtime_garbage_user_version_repair_is_not_one(self):
        user = services.create_user(self.conn, {
            "username": "staff132r", "password": "secret1",
            "role": "staff", "full_name": "Staff"})
        self.variant(
            "UPDATE users SET version = -5 WHERE id = ?", (user["id"],))
        repaired = services.update_user(
            self.conn, user["id"], {"full_name": "Staff Mới"},
            user_id=1)
        self.assertNotIn(repaired["version"], (0, 1))
        with self.assertRaises(services.GymError):
            services.update_user(
                self.conn, user["id"],
                {"full_name": "Form cũ", "expected_version": 1},
                user_id=1)

    def test_grouped_user_version_runtime_matches_ui(self):
        user = services.create_user(self.conn, {
            "username": "staff132h", "password": "secret1",
            "role": "staff", "full_name": "Staff"})
        self.variant(
            "UPDATE users SET version = CAST('1.000' AS BLOB), "
            "session_version = '２.０００' WHERE id = ?", (user["id"],))
        listed = {
            item["id"]: item
            for item in services.list_users(self.conn)}
        self.assertEqual(listed[user["id"]]["version"], 1000)
        auth = services.authenticate(self.conn, "staff132h", "secret1")
        self.assertEqual(auth["_session_version"], 2000)
        updated = services.update_user(
            self.conn, user["id"],
            {"full_name": "Staff Mới", "expected_version": 1000},
            user_id=1)
        self.assertEqual(updated["version"], 1001)


class PublicUserWhitelistTest(_Base):
    def test_legacy_extra_user_columns_do_not_leak(self):
        self.conn.execute(
            "ALTER TABLE users ADD COLUMN password_plain TEXT")
        self.conn.execute(
            "ALTER TABLE users ADD COLUMN legacy_secret TEXT")
        self.conn.execute(
            "UPDATE users SET password_plain = 'plain-secret-132', "
            "legacy_secret = 'legacy-secret-132' WHERE id = 1")
        self.conn.commit()

        listed = services.list_users(self.conn)
        auth = services.authenticate(self.conn, "admin", "admin123")
        server.TOKENS["token132"] = {
            "user_id": 1,
            "session_version": auth["_session_version"],
            "created_at": time.time()}
        token_user = server.get_token_user("token132", conn=self.conn)
        created = services.create_user(self.conn, {
            "username": "staff132x", "password": "secret1",
            "role": "staff", "full_name": "Staff"})
        updated = services.update_user(
            self.conn, created["id"], {"full_name": "Staff Mới"},
            user_id=1)

        for payload in (listed, auth, token_user, created, updated):
            text = json.dumps(payload, ensure_ascii=False)
            self.assertNotIn("password_plain", text)
            self.assertNotIn("legacy_secret", text)
            self.assertNotIn("plain-secret-132", text)
            self.assertNotIn("legacy-secret-132", text)


class SettingsVersionTest(_Base):
    def test_garbage_settings_versions_do_not_revive_stale_forms(self):
        services.set_setting(self.conn, "vietqr_version", "-5")
        services.set_setting(self.conn, "dahahi_version", "abc")
        self.conn.commit()
        self.assertEqual(
            services.get_vietqr_settings(self.conn)["version"], 0)
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["version"], 0)

        vietqr = services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "123456789",
            "account_name": "CLUB GYM", "expected_version": 0},
            user_id=1)
        self.assertNotIn(vietqr["version"], (0, 1))
        with self.assertRaises(services.GymError):
            services.update_vietqr_settings(self.conn, {
                "bank": "VCB", "account": "987654321",
                "account_name": "FORM CU", "expected_version": 1},
                user_id=1)
        self.assertEqual(
            services.get_vietqr_settings(self.conn)["account"],
            "123456789")

        dahahi = services.update_dahahi_settings(self.conn, {
            "domain": "https://dahahi.example.com",
            "expected_version": 0}, user_id=1)
        self.assertNotIn(dahahi["version"], (0, 1))
        with self.assertRaises(services.GymError):
            services.update_dahahi_settings(self.conn, {
                "domain": "https://form-cu.example.com",
                "expected_version": 1}, user_id=1)
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["domain"],
            "https://dahahi.example.com")

    def test_grouped_settings_version_matches_ui(self):
        services.set_setting(self.conn, "vietqr_version", "1.000")
        services.set_setting(self.conn, "dahahi_version", "２.０００")
        self.conn.commit()
        self.assertEqual(
            services.get_vietqr_settings(self.conn)["version"], 1000)
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["version"], 2000)
        vietqr = services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "123456789",
            "account_name": "CLUB GYM", "expected_version": 1000},
            user_id=1)
        self.assertEqual(vietqr["version"], 1001)


if __name__ == "__main__":
    unittest.main()
