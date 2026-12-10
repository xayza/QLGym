"""Vòng 102: phân quyền/tài khoản sâu lần năm.

- Tài khoản đời cũ dạng toàn giác/vô hình/BLOB (username, role,
  is_active, session_version, version, họ tên, hash mật khẩu) bị hạ
  quyền/khóa oan, seed thêm admin/admin123 mặc định thừa, tạo được
  tài khoản giả mạo trùng tên nhìn thấy, API trả bytes/vô hình.
- Mật khẩu tiếng Việt dạng tổ hợp/rời (NFC/NFD) là hai mật khẩu khác
  nhau dù gõ nhìn giống hệt.
- Mã liên kết audit_logs/trainers/PT/lớp dạng BLOB/toàn giác chưa
  chuẩn hóa như các bảng tiền/quét mặt vòng 98-100: nhật ký mất người
  làm, JSON vỡ bytes, hoa hồng PT hiện sai.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unicodedata
import unittest
from pathlib import Path

from app import server as server_module
from app import services
from app.db import hash_password, init_db


def _variant_hash(password: str) -> str:
    scheme, salt, digest = hash_password(password).split("$")
    return f"  {scheme.upper()}＄{salt.upper()}＄{digest.upper()}  "


class LegacyVariantUserMigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "old102.db"
        services._login_failures.clear()
        services._login_lockout_reported.clear()

    def tearDown(self):
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        self.tmp.cleanup()

    def _old_db(self, rows):
        conn = sqlite3.connect(self.path)
        conn.execute(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, "
            "password_hash TEXT, full_name TEXT, role TEXT, "
            "is_active INTEGER, session_version INTEGER, "
            "version INTEGER, created_at TEXT, updated_at TEXT)")
        for row in rows:
            conn.execute(
                "INSERT INTO users VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                row)
        conn.commit()
        conn.close()

    def test_fullwidth_blob_admin_rescued_without_default_seed(self):
        self._old_db([
            (1, "ａｄｍｉｎ", _variant_hash("matkhau123"),
             "Boss\u200b\u202e", "ａｄｍｉｎ", b"1", b"2", "２",
             "2026-01-01 00:00:00", "2026-01-01 00:00:00"),
            (2, "nv\u200b", hash_password("matkhau123"), "Nhân Viên",
             "ｓｔａｆｆ", "ｙｅｓ", "１", b"3",
             "2026-01-01 00:00:00", "2026-01-01 00:00:00"),
        ])
        conn = init_db(self.path)
        try:
            rows = conn.execute(
                "SELECT username, full_name, role, is_active, "
                "session_version, version FROM users ORDER BY id"
            ).fetchall()
            # Không seed thêm admin/admin123 mặc định thừa.
            self.assertEqual(len(rows), 2)
            self.assertEqual(tuple(rows[0]),
                             ("admin", "Boss", "admin", 1, 2, 2))
            self.assertEqual(tuple(rows[1]),
                             ("nv", "Nhân Viên", "staff", 1, 1, 3))
            user = services.authenticate(conn, "admin", "matkhau123")
            self.assertEqual(user["username"], "admin")
            self.assertEqual(user["role"], "admin")
            self.assertEqual(user["_session_version"], 2)
            # Gõ toàn giác/vô hình cũng vào đúng tài khoản duy nhất đó.
            self.assertEqual(
                services.authenticate(
                    conn, "ａｄｍｉｎ", "matkhau123")["id"], 1)
            self.assertEqual(
                services.authenticate(conn, "nv", "matkhau123")["id"], 2)
            with self.assertRaises(services.GymError):
                services.authenticate(conn, "admin", "admin123")
        finally:
            conn.close()

    def test_lookalike_collision_keeps_exact_accounts(self):
        # DB cũ đã có cả hai dạng: không tự hợp nhất hai tài khoản,
        # gõ dạng nào vào đúng tài khoản dạng đó, không seed mặc định.
        self._old_db([
            (1, "admin", hash_password("staffpass1"), "Staff",
             "staff", 1, 0, 0, "2026-01-01 00:00:00",
             "2026-01-01 00:00:00"),
            (2, "ａｄｍｉｎ", hash_password("adminpass1"), "Boss",
             "admin", 1, 0, 0, "2026-01-01 00:00:00",
             "2026-01-01 00:00:00"),
        ])
        conn = init_db(self.path)
        try:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 2)
            self.assertEqual(
                services.authenticate(conn, "admin", "staffpass1")["id"], 1)
            self.assertEqual(
                services.authenticate(
                    conn, "ａｄｍｉｎ", "adminpass1")["id"], 2)
        finally:
            conn.close()


class RuntimeVariantUserTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "runtime102.db")
        self.admin_id = self.conn.execute(
            "SELECT id FROM users WHERE username = 'admin'").fetchone()[0]
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        server_module.TOKENS.clear()

    def tearDown(self):
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        server_module.TOKENS.clear()
        self.conn.close()
        self.tmp.cleanup()

    def test_variant_inserted_after_migration(self):
        # Mô phỏng DB bị sửa ngoài app / bản cũ không có CHECK role.
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        cur = self.conn.execute(
            "INSERT INTO users(username, password_hash, full_name, role, "
            "is_active, session_version, version) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("ｂｏｓｓ", hash_password("bosspass1"), b"Boss",
             "admin\u200b", b"1", "２", "３"))
        boss_id = int(cur.lastrowid)
        self.conn.commit()
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")
        users = {row["id"]: row for row in services.list_users(self.conn)}
        boss = users[boss_id]
        self.assertEqual(boss["username"], "boss")
        self.assertEqual(boss["full_name"], "Boss")
        self.assertEqual(boss["role"], "admin")
        self.assertEqual(boss["is_active"], 1)
        self.assertEqual(boss["version"], 3)
        json.dumps(users)
        user = services.authenticate(self.conn, "boss", "bosspass1")
        self.assertEqual(user["username"], "boss")
        self.assertEqual(user["role"], "admin")
        self.assertEqual(user["_session_version"], 2)
        # Không tạo thêm tài khoản giả mạo trùng tên nhìn thấy.
        with self.assertRaises(services.GymError):
            services.create_user(self.conn, {
                "username": "boss", "password": "matkhau123",
                "full_name": "Giả", "role": "staff",
            }, user_id=self.admin_id)
        # Token của boss biến thể vẫn nhận đúng quyền admin.
        server_module.TOKENS["tok102"] = {
            "user_id": boss_id, "session_version": 2,
            "created_at": 9999999999.0,
        }
        # created_at tương lai xa bị prune; dùng mốc hiện tại thật.
        import time
        server_module.TOKENS["tok102"]["created_at"] = time.time()
        token_user = server_module.get_token_user("tok102", self.conn)
        self.assertEqual(token_user["username"], "boss")
        self.assertEqual(token_user["full_name"], "Boss")
        self.assertEqual(token_user["role"], "admin")
        json.dumps(token_user)
        # Hạ quyền admin gốc không bị chặn oan: boss biến thể là admin
        # đang dùng thật.
        updated = services.update_user(
            self.conn, self.admin_id, {"role": "staff"},
            user_id=boss_id)
        self.assertEqual(updated["role"], "staff")

    def test_create_user_variant_role_and_explicit_inactive(self):
        created = services.create_user(self.conn, {
            "username": "khoa", "password": "matkhau123",
            "full_name": "Khóa", "role": "ａｄｍｉｎ",
            "is_active": False,
        }, user_id=self.admin_id)
        self.assertEqual(created["role"], "admin")
        self.assertEqual(created["is_active"], 0)
        with self.assertRaises(services.GymError):
            services.authenticate(self.conn, "khoa", "matkhau123")
        with self.assertRaises(services.GymError):
            services.create_user(self.conn, {
                "username": "rac", "password": "matkhau123",
                "full_name": "Rác", "role": "staff",
                "is_active": "linh tinh",
            }, user_id=self.admin_id)

    def test_password_nfc_nfd_equivalence(self):
        composed = unicodedata.normalize("NFC", "mậtkhẩu123")
        decomposed = unicodedata.normalize("NFD", "mậtkhẩu123")
        self.assertNotEqual(composed, decomposed)
        services.create_user(self.conn, {
            "username": "viet", "password": decomposed,
            "full_name": "Việt", "role": "staff",
        }, user_id=self.admin_id)
        self.assertEqual(
            services.authenticate(self.conn, "viet", composed)["username"],
            "viet")
        # Hash đời cũ băm nguyên dạng rời cũng đăng nhập bằng dạng tổ hợp.
        salt = "0123456789abcdef0123456789abcdef"
        digest = hashlib.pbkdf2_hmac(
            "sha256", decomposed.encode("utf-8"),
            bytes.fromhex(salt), 120_000).hex()
        self.conn.execute(
            "INSERT INTO users(username, password_hash, full_name, role) "
            "VALUES (?, ?, ?, 'staff')",
            ("cu", f"pbkdf2_sha256${salt}${digest}", "Cũ"))
        self.conn.commit()
        self.assertEqual(
            services.authenticate(self.conn, "cu", composed)["username"],
            "cu")


class AuditTrainerLegacyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "audit102.db"
        self.conn = init_db(self.path)
        self.admin_id = self.conn.execute(
            "SELECT id FROM users WHERE username = 'admin'").fetchone()[0]

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_audit_and_trainer_variant_values(self):
        # Dữ liệu đời cũ nhập khi FK tắt.
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(
            "INSERT INTO audit_logs(user_id, action, detail, created_at) "
            "VALUES (?, ?, ?, ?)",
            (b"1", "ｌｏｇｉｎ＿ｓｕｃｃｅｓｓ", b"Boss vao",
             b"2026-01-01 00:00:00"))
        cur = self.conn.execute(
            "INSERT INTO trainers(user_id, full_name, phone, specialty, "
            "commission_percent, is_active, deleted_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (b"1", b"PT Boss", "０９０１０００１０２",
             "Tăng cơ\u200b", "１０", "ｙｅｓ", ""))
        trainer_id = int(cur.lastrowid)
        member = self.conn.execute(
            "INSERT INTO members(code, full_name, phone) "
            "VALUES ('HV102', 'Hội Viên', '0901000102')")
        self.conn.execute(
            "INSERT INTO pt_sessions(trainer_id, member_id, scheduled_at, "
            "status, price_vnd, commission_vnd) VALUES (?, ?, ?, ?, ?, ?)",
            (str(trainer_id).encode(), "１", "2026-01-01 10:00:00",
             "completed", b"200000", b"20000"))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")

        logs = services.list_audit_logs(self.conn, 10)
        row = next(item for item in logs
                   if item["detail"] == "Boss vao")
        self.assertEqual(row["user_id"], self.admin_id)
        self.assertEqual(row["username"], "admin")
        self.assertEqual(row["action"], "login_success")
        self.assertEqual(row["created_at"], "2026-01-01 00:00:00")
        json.dumps(logs)

        trainers = services.list_trainers(self.conn)
        trainer = next(item for item in trainers
                       if item["id"] == trainer_id)
        self.assertEqual(trainer["user_id"], self.admin_id)
        self.assertEqual(trainer["full_name"], "PT Boss")
        self.assertEqual(trainer["phone"], "0901000102")
        self.assertEqual(trainer["specialty"], "Tăng cơ")
        self.assertEqual(trainer["commission_percent"], 10)
        self.assertEqual(trainer["is_active"], 1)
        self.assertEqual(trainer["sessions_total"], 1)
        self.assertEqual(trainer["commission_total_vnd"], 20000)
        self.assertIsNone(trainer["deleted_at"])
        json.dumps(services.strip_trainer_financials(trainers, "trainer"))

        # Mở lại DB: mã liên kết BLOB/toàn giác được chuẩn hóa trong DB
        # như các bảng vòng 98-100, không chỉ che ở API.
        self.conn.close()
        self.conn = init_db(self.path)
        audit_user = self.conn.execute(
            "SELECT user_id FROM audit_logs WHERE detail = 'Boss vao'"
        ).fetchone()[0]
        trainer_user = self.conn.execute(
            "SELECT user_id FROM trainers WHERE id = ?",
            (trainer_id,)).fetchone()[0]
        session_refs = self.conn.execute(
            "SELECT trainer_id, member_id FROM pt_sessions").fetchone()
        self.assertEqual(audit_user, self.admin_id)
        self.assertEqual(trainer_user, self.admin_id)
        self.assertEqual(tuple(session_refs),
                         (trainer_id, int(member.lastrowid)))


if __name__ == "__main__":
    unittest.main()
