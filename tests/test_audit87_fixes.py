"""Vòng 87: phân quyền/tài khoản sâu lần bốn.

- Tài khoản đời cũ role/is_active/session_version/version dạng biến thể
  làm danh sách hiện sai, sửa từng phần vỡ và hạ quyền quản trị viên
  cuối cùng lách được kiểm tra.
- Tên đăng nhập/họ tên chỉ gồm dấu tổ hợp hiện trống; sửa tài khoản gửi
  username khác/mật khẩu sai kiểu bị bỏ qua lặng lẽ.
- Mốc khóa đăng nhập ở tương lai/Infinity khóa vĩnh viễn; token
  created_at=NaN không hết hạn.
- Tạo hồ sơ PT nhận tên xuống dòng/chèn nhật ký giả, trường list/dict
  thành chuỗi rác, hoa hồng lẻ/bool và user_id không tồn tại vỡ FK thô.
- Nhật ký chưa làm sạch tập trung; đường trái quyền đổi hậu tố tùy ý
  hoặc thử đổi cài đặt lặp lại làm phình nhật ký; xuất CSV nhạy cảm
  chưa ghi người xuất.
"""
from __future__ import annotations

import json
import math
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

from app import server as server_module
from app import services
from app.db import hash_password, init_db

APP_DIR = Path(__file__).resolve().parent.parent


def _old_users_db(path: Path, rows: list[tuple]) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, "
        "password_hash TEXT, full_name TEXT, role TEXT, is_active INTEGER)")
    for index, (username, role, is_active) in enumerate(rows, 1):
        conn.execute(
            "INSERT INTO users VALUES (?, ?, ?, ?, ?, ?)",
            (index, username, hash_password("matkhau123"), username,
             role, is_active))
    conn.commit()
    conn.close()


class LegacyUserCanonicalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "old87.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_list_and_partial_update_canonicalize_legacy_user(self):
        _old_users_db(self.path, [("boss", "admin", 1), ("nv", "staff", 1)])
        conn = init_db(self.path)
        try:
            # Dữ liệu biến thể lọt vào sau migration (bản app cũ cùng DB):
            # đăng nhập vẫn nhận boss là admin đang dùng, nên danh sách và
            # form sửa phải hiện đúng như vậy, không hiện role lạ/trạng
            # thái truthy sai hoặc chặn sửa họ tên.
            conn.execute(
                "UPDATE users SET role = ' Admin ', is_active = 'false', "
                "full_name = ? WHERE id = 1", ("\u0301",))
            conn.execute(
                "UPDATE users SET role = ' Staff ', is_active = 2, "
                "session_version = 'abc', version = 'abc' WHERE id = 2")
            conn.commit()
            users = {row["username"]: row for row in services.list_users(conn)}
            self.assertEqual(users["boss"]["role"], "admin")
            self.assertEqual(users["boss"]["is_active"], 0)
            self.assertEqual(users["nv"]["role"], "staff")
            self.assertEqual(users["nv"]["is_active"], 1)
            self.assertEqual(users["nv"]["version"], 0)

            updated = services.update_user(
                conn, 2, {"full_name": "Nhân Viên Mới"}, user_id=1)
            self.assertEqual(updated["role"], "staff")
            self.assertEqual(updated["is_active"], 1)
            row = conn.execute(
                "SELECT role, is_active, session_version, version "
                "FROM users WHERE id = 2").fetchone()
            # session_version/version rác sửa về số mới lớn (vòng
            # 117/132), không ghi lại 1 làm token/form cũ version 1
            # sống lại.
            self.assertEqual((row[0], row[1]), ("staff", 1))
            self.assertGreater(row[2], 1)
            self.assertGreater(row[3], 1)
        finally:
            conn.close()

    def test_legacy_variant_sole_admin_cannot_be_demoted_or_locked(self):
        _old_users_db(self.path, [("boss", "admin", 1)])
        conn = init_db(self.path)
        try:
            conn.execute(
                "UPDATE users SET role = ' Admin ', is_active = 2 WHERE id = 1")
            conn.commit()
            for payload in ({"role": "staff", "is_active": True},
                            {"role": "admin", "is_active": False}):
                with self.subTest(payload=payload):
                    with self.assertRaises(services.GymError):
                        services.update_user(conn, 1, payload, user_id=1)
            row = conn.execute(
                "SELECT role, is_active FROM users WHERE id = 1").fetchone()
            self.assertEqual(services._canonical_role(row[0]), "admin")
            self.assertTrue(services._user_is_active(row[1]))
        finally:
            conn.close()

    def test_other_legacy_admin_counts_for_last_admin_check(self):
        _old_users_db(self.path, [("boss", "admin", 1), ("boss2", "staff", 1)])
        conn = init_db(self.path)
        try:
            conn.execute(
                "UPDATE users SET role = ' Admin ', is_active = 'yes' "
                "WHERE id = 2")
            conn.commit()
            updated = services.update_user(
                conn, 1, {"role": "staff"}, user_id=2)
            self.assertEqual(updated["role"], "staff")
        finally:
            conn.close()


class UserPayloadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "u87.db")
        self.admin_id = self.conn.execute(
            "SELECT id FROM users WHERE username = 'admin'").fetchone()[0]

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_username_and_full_name_must_be_visible(self):
        for username in ("\u0301", "...", "---"):
            with self.subTest(username=repr(username)):
                with self.assertRaises(services.GymError):
                    services.create_user(self.conn, {
                        "username": username, "password": "matkhau123",
                        "full_name": "Nhân Viên", "role": "staff",
                    }, user_id=self.admin_id)
        with self.assertRaises(services.GymError):
            services.create_user(self.conn, {
                "username": "nv87", "password": "matkhau123",
                "full_name": "\u0301", "role": "staff",
            }, user_id=self.admin_id)
        user = services.create_user(self.conn, {
            "username": "nv87", "password": "matkhau123",
            "full_name": "Nhân Viên", "role": " Staff ",
        }, user_id=self.admin_id)
        self.assertEqual(user["role"], "staff")
        with self.assertRaises(services.GymError):
            services.update_user(
                self.conn, user["id"], {"full_name": "\u0301"},
                user_id=self.admin_id)

    def test_update_user_rejects_silent_username_and_password_garbage(self):
        user = services.create_user(self.conn, {
            "username": "nv87b", "password": "matkhau123",
            "full_name": "Nhân Viên", "role": "staff",
        }, user_id=self.admin_id)
        for payload in ({"username": "khac87"}, {"password": False},
                        {"password": None}, {"password": 123456}):
            with self.subTest(payload=payload):
                with self.assertRaises(services.GymError):
                    services.update_user(
                        self.conn, user["id"], payload,
                        user_id=self.admin_id)
        # Để trống mật khẩu vẫn là không đổi như form giao diện.
        updated = services.update_user(
            self.conn, user["id"], {"password": "", "role": " Trainer "},
            user_id=self.admin_id)
        self.assertEqual(updated["role"], "trainer")
        detail = self.conn.execute(
            "SELECT detail FROM audit_logs WHERE action = 'update_user' "
            "ORDER BY id DESC LIMIT 1").fetchone()[0]
        self.assertIn("nv87b", detail)


class LoginLockAndTokenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "lock87.db")
        services._login_failures.pop("admin", None)
        services._login_lockout_reported.discard("admin")
        server_module.TOKENS.clear()

    def tearDown(self):
        services._login_failures.pop("admin", None)
        services._login_lockout_reported.discard("admin")
        server_module.TOKENS.clear()
        self.conn.close()
        self.tmp.cleanup()

    def test_future_or_infinite_failure_stamps_do_not_lock_forever(self):
        now = time.time()
        for stamps in ([now + 10**9] * 5, [math.inf] * 5):
            with self.subTest(stamp=stamps[0]):
                services._login_failures["admin"] = list(stamps)
                self.assertEqual(
                    services.authenticate(
                        self.conn, "admin", "admin123")["username"],
                    "admin")
                services._login_failures.pop("admin", None)
                self.conn.execute(
                    "INSERT OR REPLACE INTO app_settings(key, value) "
                    "VALUES (?, ?)",
                    (services._login_failure_db_key("admin"),
                     json.dumps({"stamps": stamps, "reported": False})))
                self.conn.commit()
                self.assertEqual(
                    services.authenticate(
                        self.conn, "admin", "admin123")["username"],
                    "admin")

    def test_nan_token_created_at_expires(self):
        server_module.TOKENS["tok87"] = {
            "user_id": 1, "session_version": 0,
            "created_at": math.nan,
        }
        server_module._prune_expired_tokens()
        self.assertNotIn("tok87", server_module.TOKENS)


class TrainerProfileValidationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "pt87.db")
        self.admin_id = self.conn.execute(
            "SELECT id FROM users WHERE username = 'admin'").fetchone()[0]

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_create_trainer_rejects_garbage_and_audit_injection(self):
        payloads = [
            {"full_name": "PT\nFAKE audit"},
            {"full_name": "\u0301"},
            {"full_name": ["PT"]},
            {"full_name": "PT", "phone": ["090"]},
            {"full_name": "PT", "phone": "x" * 1000},
            {"full_name": "PT", "specialty": "\u202eabc"},
            {"full_name": "PT", "commission_percent": True},
            {"full_name": "PT", "commission_percent": 1.9},
            {"full_name": "PT", "commission_percent": "abc"},
            {"full_name": "PT", "user_id": 999999},
            {"full_name": "PT", "user_id": True},
        ]
        for payload in payloads:
            with self.subTest(payload=str(payload)[:60]):
                with self.assertRaises(services.GymError):
                    services.create_trainer(
                        self.conn, payload, user_id=self.admin_id)
        trainer = services.create_trainer(self.conn, {
            "full_name": "PT Thật", "phone": "0901000087",
            "specialty": "Tăng cơ", "commission_percent": "30",
            "user_id": self.admin_id,
        }, user_id=self.admin_id)
        self.assertEqual(trainer["commission_percent"], 30)
        details = [row[0] for row in self.conn.execute(
            "SELECT detail FROM audit_logs WHERE action = 'create_trainer'")]
        # Vòng 222: nhật ký thêm hoa hồng + tài khoản gắn kèm.
        self.assertEqual(details, ["PT Thật: hoa hồng 30%, tài khoản #1"])
        with self.assertRaises(services.GymError):
            services.delete_trainer(
                self.conn, 999999, user_id=self.admin_id)


class AuditSanitizeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit87.db")
        self.admin_id = self.conn.execute(
            "SELECT id FROM users WHERE username = 'admin'").fetchone()[0]

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_audit_write_and_legacy_list_are_sanitized_and_capped(self):
        services.audit(
            self.conn, self.admin_id, "create_trainer",
            "PT\nFAKE\u202e" + "x" * 5000)
        self.conn.execute(
            "INSERT INTO audit_logs(user_id, action, detail) VALUES (?, ?, ?)",
            (self.admin_id, "old\nFAKE", "dòng 1\ndòng 2\u202e" + "y" * 5000))
        self.conn.commit()
        rows = services.list_audit_logs(self.conn, 10)
        for row in rows:
            self.assertNotIn("\n", row["action"])
            self.assertNotIn("\n", row["detail"])
            self.assertNotIn("\u202e", row["detail"])
            self.assertLessEqual(len(row["detail"]), 1000)


class PermissionAuditHttpTest(unittest.TestCase):
    PORT = 8799

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        env = dict(os.environ, QLGYM_DB=str(Path(cls.tmp.name) / "http87.db"))
        cls.proc = subprocess.Popen(
            [sys.executable, "run.py", "--port", str(cls.PORT), "--no-browser"],
            cwd=str(APP_DIR), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{cls.PORT}/", timeout=1)
                break
            except Exception:
                time.sleep(0.3)
        else:
            raise RuntimeError("không khởi động được server test vòng 87")
        cls.admin = cls._login("admin", "admin123")
        for username, role in (("nv87http", "staff"),
                               ("pt87http", "trainer")):
            status, _ = cls._request(
                "POST", "/api/users", token=cls.admin,
                body={"username": username, "password": "matkhau123",
                      "role": role})
            assert status == 200, username
        cls.staff = cls._login("nv87http", "matkhau123")
        cls.trainer = cls._login("pt87http", "matkhau123")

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
        request = urllib.request.Request(
            f"http://127.0.0.1:{cls.PORT}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {token}"} if token else {})},
            method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read().decode(
                    "utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")

    @classmethod
    def _login(cls, username, password):
        status, body = cls._request(
            "POST", "/api/login",
            body={"username": username, "password": password})
        assert status == 200, (username, body)
        return json.loads(body)["token"]

    def _audit_rows(self):
        status, body = self._request(
            "GET", "/api/audit-logs?limit=1000", token=self.admin)
        self.assertEqual(status, 200)
        return json.loads(body)

    def test_denied_audit_throttled_for_arbitrary_paths_and_settings(self):
        for index in range(8):
            self.assertEqual(self._request(
                "POST", f"/api/users-spam87-{index}",
                token=self.trainer, body={})[0], 401)
            self.assertEqual(self._request(
                "PUT", f"/api/settings/spam87-{index}",
                token=self.staff, body={})[0], 401)
        rows = self._audit_rows()
        denied = [row for row in rows
                  if row["action"] == "access_denied"
                  and row["username"] == "pt87http"]
        settings_denied = [row for row in rows
                           if row["action"] == "settings_change_denied"
                           and row["username"] == "nv87http"]
        self.assertEqual(len(denied), 1, denied)
        self.assertEqual(len(settings_denied), 1, settings_denied)
        for row in denied + settings_denied:
            self.assertLess(len(row["detail"]), 300)

    def test_staff_csv_export_is_audited(self):
        status, _ = self._request(
            "GET", "/api/reports/export?kind=members", token=self.staff)
        self.assertEqual(status, 200)
        rows = [row for row in self._audit_rows()
                if row["action"] == "export_data"]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["username"], "nv87http")
        self.assertIn("members", rows[0]["detail"])


if __name__ == "__main__":
    unittest.main()
