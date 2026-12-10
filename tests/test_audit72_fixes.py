"""Vòng 72: phân quyền/tài khoản sâu lần ba."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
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
            (index, username, hash_password("matkhau123"), username, role, is_active))
    conn.commit()
    conn.close()


class LegacyUsersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "old72.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_legacy_role_and_active_normalized_no_default_admin(self):
        _old_users_db(self.path, [
            ("boss", "Admin", 1),
            ("mgr", "manager", 1),
            ("ptold", " trainer ", 1),
            ("two", "staff", 2),
            ("yes72", "staff", "yes"),
            ("neg72", "staff", -1),
            ("off72", "staff", "false"),
        ])
        conn = init_db(self.path)
        try:
            users = {
                row[0]: (row[1], row[2])
                for row in conn.execute("SELECT username, role, is_active FROM users")
            }
            # Đã có quản trị viên (dù role cũ viết hoa) thì không seed thêm
            # tài khoản admin/admin123 mặc định.
            self.assertNotIn("admin", users)
            self.assertEqual(users["boss"], ("admin", 1))
            # Role lạ hạ xuống quyền thấp nhất, không fail-open kiểu nhân viên.
            self.assertEqual(users["mgr"], ("trainer", 1))
            self.assertEqual(users["ptold"], ("trainer", 1))
            self.assertEqual(users["two"], ("staff", 1))
            self.assertEqual(users["yes72"], ("staff", 1))
            self.assertEqual(users["neg72"], ("staff", 0))
            self.assertEqual(users["off72"], ("staff", 0))
            self.assertEqual(
                services.authenticate(conn, "boss", "matkhau123")["role"], "admin")
            self.assertEqual(
                services.authenticate(conn, "mgr", "matkhau123")["role"], "trainer")
            self.assertEqual(
                services.authenticate(conn, "two", "matkhau123")["role"], "staff")
            for username in ("neg72", "off72"):
                with self.subTest(username=username):
                    with self.assertRaises(services.GymError):
                        services.authenticate(conn, username, "matkhau123")
        finally:
            conn.close()

    def test_legacy_admin_username_variant_blocks_seed(self):
        _old_users_db(self.path, [("Admin", "staff", 1)])
        conn = init_db(self.path)
        try:
            names = [row[0] for row in conn.execute("SELECT username FROM users")]
            self.assertEqual(names, ["Admin"])
        finally:
            conn.close()

    def test_seeded_admin_active_on_legacy_table_without_defaults(self):
        _old_users_db(self.path, [("nvold", "staff", 1)])
        conn = init_db(self.path)
        try:
            row = conn.execute(
                "SELECT role, is_active FROM users WHERE username = 'admin'").fetchone()
            self.assertEqual(tuple(row), ("admin", 1))
            self.assertEqual(
                services.authenticate(conn, "admin", "admin123")["role"], "admin")
        finally:
            conn.close()


class UsernameImpersonationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "u72.db")
        self.admin_id = self.conn.execute(
            "SELECT id FROM users WHERE username = 'admin'").fetchone()[0]

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_invisible_bidi_fullwidth_usernames_rejected(self):
        for username in ("admin\u200b", "admin\u202e", "ａｄｍｉｎ", "nv\u2060x"):
            with self.subTest(username=repr(username)):
                with self.assertRaises(services.GymError):
                    services.create_user(self.conn, {
                        "username": username, "password": "matkhau123",
                        "role": "staff"}, self.admin_id)

    def test_full_name_control_and_invisible_rejected(self):
        for index, full_name in enumerate(
                ("A\nFAKE audit", "A\u202eB", "A\u200bB", "A\x00B")):
            with self.subTest(full_name=repr(full_name)):
                with self.assertRaises(services.GymError):
                    services.create_user(self.conn, {
                        "username": f"fn72_{index}", "password": "matkhau123",
                        "role": "staff", "full_name": full_name}, self.admin_id)

    def test_nfc_username_stored_composed_and_login_decomposed(self):
        decomposed = unicodedata.normalize("NFD", "äbc72")
        user = services.create_user(self.conn, {
            "username": decomposed, "password": "matkhau123", "role": "staff"},
            self.admin_id)
        self.assertEqual(user["username"], unicodedata.normalize("NFC", "äbc72"))
        with self.assertRaises(services.GymError):
            services.create_user(self.conn, {
                "username": "äbc72", "password": "matkhau123", "role": "admin"},
                self.admin_id)
        logged = services.authenticate(self.conn, decomposed, "matkhau123")
        self.assertEqual(logged["username"], user["username"])


class LoginAuditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "l72.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_rotating_failed_logins_do_not_flood_audit(self):
        for index in range(40):
            with self.assertRaises(services.GymError):
                services.authenticate(self.conn, f"ghost72_{index}", "sai123456")
        rows = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action = 'login_failed'"
        ).fetchone()[0]
        self.assertLessEqual(rows, 20)

    def test_login_success_audited(self):
        services.authenticate(self.conn, "admin", "admin123")
        rows = self.conn.execute(
            "SELECT user_id, detail FROM audit_logs WHERE action = 'login_success'"
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertIn("admin", rows[0][1])

    def test_login_failure_table_bounded(self):
        now = time.time()
        services._login_failures.clear()
        try:
            for index in range(5001):
                services._login_failures[f"old72_{index}"] = [now - 10]
            with self.assertRaises(services.GymError):
                services.authenticate(self.conn, "ghost72_new", "sai123456")
            self.assertLessEqual(len(services._login_failures), 5001)
            self.assertIn("ghost72_new", services._login_failures)
        finally:
            services._login_failures.clear()
            services._login_lockout_reported.clear()


class TrainerStripTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "t72.db")
        self.admin_id = self.conn.execute(
            "SELECT id FROM users WHERE username = 'admin'").fetchone()[0]
        self.member = services.create_member(self.conn, {
            "full_name": "Probe 72", "phone": "0901007299",
            "email": "p72@example.vn", "address": "Dia chi rieng 72",
            "birth_date": "1990-01-02", "note": "Ghi chu rieng 72",
        }, self.admin_id)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_trainer_member_personal_fields_stripped(self):
        listed = services.strip_member_list_financials(
            services.list_members(self.conn), "trainer")[0]
        detail = services.strip_member_detail_financials(
            services.member_detail(self.conn, self.member["id"]), "trainer")
        for member in (listed, detail["member"]):
            self.assertEqual(member["address"], "")
            self.assertIn(member["birth_date"], ("", None))
            self.assertEqual(member["note"], "")
            self.assertEqual(member["debt_vnd"], 0)
            # Điện thoại/email giao diện PT đang hiện nên giữ nguyên.
            self.assertEqual(member["phone"], "0901007299")

    def test_trainer_dashboard_stock_and_phones_stripped(self):
        services.create_product(self.conn, {
            "name": "Nuoc 72", "price_vnd": 10000, "stock": 2}, self.admin_id)
        dash = services.strip_dashboard_financials(
            services.dashboard(self.conn), "trainer")
        self.assertEqual(dash["low_stock_products"], [])
        for key in ("expiring_soon", "trials", "birthdays"):
            for item in dash[key]:
                self.assertEqual(item.get("phone", ""), "")


class TokenCompareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "s72.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_non_ascii_tokens_do_not_crash_compare(self):
        self.conn.execute(
            "INSERT INTO app_settings(key, value) VALUES ('vietqr_sepay_token', 'é') "
            "ON CONFLICT(key) DO UPDATE SET value = 'é'")
        self.conn.commit()
        # Header HTTP đọc dạng latin-1 nên mã có dấu gửi qua mạng thành
        # chuỗi mojibake: phải báo sai mã thân thiện, không vỡ TypeError.
        mojibake = "é".encode("utf-8").decode("latin-1")
        self.assertFalse(services._sepay_token_current(self.conn, mojibake))
        with self.assertRaises(services.GymError):
            services.apply_sepay_webhook(self.conn, {}, mojibake)
        self.assertFalse(services._token_equals("é", "é".encode("utf-8").decode("latin-1")))
        self.assertTrue(services._token_equals("abc123", "abc123"))

    def test_sepay_token_must_be_ascii_printable(self):
        with self.assertRaises(services.GymError):
            services.update_vietqr_settings(
                self.conn, {"sepay_token": "mã-sepay-é"})


class SessionTokenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "sess72.db")
        self.old_env = os.environ.get("QLGYM_DB")
        os.environ["QLGYM_DB"] = self.db_path
        conn = init_db(self.db_path)
        self.admin_id = conn.execute(
            "SELECT id FROM users WHERE username = 'admin'").fetchone()[0]
        conn.close()

    def tearDown(self):
        server_module.TOKENS.clear()
        if self.old_env is None:
            os.environ.pop("QLGYM_DB", None)
        else:
            os.environ["QLGYM_DB"] = self.old_env
        self.tmp.cleanup()

    def test_future_created_token_rejected(self):
        server_module.TOKENS["tok72future"] = {
            "user_id": self.admin_id, "session_version": 0,
            "created_at": time.time() + 3600}
        self.assertIsNone(server_module.get_token_user("tok72future"))

    def test_text_session_version_does_not_crash(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "UPDATE users SET session_version = 'abc' WHERE id = ?", (self.admin_id,))
        conn.commit()
        conn.close()
        server_module.TOKENS["tok72text"] = {
            "user_id": self.admin_id, "session_version": 999,
            "created_at": time.time()}
        # Migration chuẩn hóa session_version rác về 0, token lệch version
        # bị đá ra thay vì vỡ ValueError thành lỗi 500.
        self.assertIsNone(server_module.get_token_user("tok72text"))


class DeniedAuditHttp72Test(unittest.TestCase):
    PORT = 8793

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        env = dict(os.environ, QLGYM_DB=str(Path(cls.tmp.name) / "http72.db"))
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
            raise RuntimeError("không khởi động được server test vòng 72")
        cls.admin = cls._login("admin", "admin123")
        assert cls._request("POST", "/api/users", token=cls.admin, body={
            "username": "nv72http", "password": "matkhau123", "role": "staff"})[0] == 200
        assert cls._request("POST", "/api/users", token=cls.admin, body={
            "username": "pt72http", "password": "matkhau123", "role": "trainer"})[0] == 200
        cls.staff = cls._login("nv72http", "matkhau123")
        cls.trainer = cls._login("pt72http", "matkhau123")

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
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            f"http://127.0.0.1:{cls.PORT}{path}", data=data,
            headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    @classmethod
    def _login(cls, username, password):
        status, body = cls._request(
            "POST", "/api/login", body={"username": username, "password": password})
        assert status == 200, body
        return json.loads(body)["token"]

    def test_denied_sensitive_access_audited_once(self):
        self.assertEqual(self._request("GET", "/api/backup", token=self.staff)[0], 401)
        self.assertEqual(self._request("GET", "/api/backup", token=self.staff)[0], 401)
        self.assertEqual(self._request("GET", "/api/invoices", token=self.trainer)[0], 401)
        status, body = self._request("GET", "/api/audit-logs?limit=100", token=self.admin)
        self.assertEqual(status, 200)
        denied = [row for row in json.loads(body) if row["action"] == "access_denied"]
        backup_denied = [row for row in denied if "/api/backup" in row["detail"]]
        invoice_denied = [row for row in denied if "/api/invoices" in row["detail"]]
        self.assertEqual(len(backup_denied), 1, denied)
        self.assertEqual(len(invoice_denied), 1, denied)

    def test_logout_audited_and_token_dead(self):
        token = self._login("nv72http", "matkhau123")
        self.assertEqual(self._request("POST", "/api/logout", token=token, body={})[0], 200)
        self.assertEqual(self._request("GET", "/api/members", token=token)[0], 401)
        status, body = self._request("GET", "/api/audit-logs?limit=100", token=self.admin)
        self.assertEqual(status, 200)
        actions = [row["action"] for row in json.loads(body)]
        self.assertIn("login_success", actions)
        self.assertIn("logout", actions)


if __name__ == "__main__":
    unittest.main()
